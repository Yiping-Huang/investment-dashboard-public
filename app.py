"""Read-only Streamlit dashboard for public deployment exports."""

from __future__ import annotations

from calculations import (
    DEFAULT_SYMBOL,
    DEFAULT_TARGET_CAGR,
    COMFORT_ZONE_MULTIPLIER,
    EMA_PERIODS,
    VANCOUVER_TZ,
    ACCOUNT_TYPE_LABELS,
    REGISTERED_ACCOUNT_TYPES,
    AMOUNT_ONLY_BUY_ASSET_TYPES,
    TERM_HOLDING_ASSET_TYPES,
    PORTFOLIO_ASSET_TYPES,
    PREFERRED_HOLDING_SYMBOLS,
    calculate_registered_room_status,
    account_type_label,
    active_detail_rows,
    public_active_holdings_overview_rows as active_holdings_overview_rows,
    add_allocation_value,
    build_account_income_row,
    public_build_global_portfolio_overview as build_global_portfolio_overview,
    build_public_live_investment_income_row,
    cash_dividend_data,
    cash_position_summary,
    compact_horizon_label,
    ensure_principal_value_column,
    expected_distribution_dates,
    holding_income_adjustments,
    holding_principal_adjustments,
    holding_summary,
    holding_symbol_options,
    holdings_display_name,
    holdings_overview_label,
    investment_triangle_distribution,
    investment_triangle_weighted_scores,
    last_business_day_next_month,
    latest_comparison_metrics,
    latest_ema_data,
    latest_metric_row,
    metric_date_label,
    metric_percent_label,
    portfolio_horizon_bucket,
    portfolio_initials,
    portfolio_metadata_by_name,
    portfolio_page_options,
    public_portfolio_status_label as portfolio_status_label,
    public_position_value_data as position_value_data,
    principal_growth_axis_name,
    sort_by_available_columns,
    public_svg_triangle_radar as svg_triangle_radar,
    public_time_progress_against_max_horizon as time_progress_against_max_horizon,
    transaction_cash_amount,
    yield_chart_data,
)

import os
import calculations as calc
from html import escape
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import altair as alt
from itertools import cycle

import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components


DEFAULT_PRICE_SCHEMA = "market"
DEFAULT_PORTFOLIO_SCHEMA = "portfolio"
EMA_HISTORY_DAYS = 420
SECTION_OVERVIEW = "Overview"
SECTION_ACCOUNTS_TAX = "Accounts and Tax"
SECTION_ASSETS = "Assets"
SECTION_PORTFOLIOS = "Portfolios"
SECTION_HOLDINGS = "Holdings"
SECTION_RESEARCH = "Research"
HISTORY_WINDOW_OPTIONS = {
    "All Time": None,
    "1 Week": 7,
    "2 Weeks": 14,
    "30 Days": 30,
    "45 Days": 45,
    "60 Days": 60,
    "90 Days": 90,
    "120 Days": 120,
    "180 Days": 180,
    "270 Days": 270,
    "1 Year": 365,
    "18 Months": 545,
    "2 Years": 730,
}
PORTFOLIO_TAB_PROGRESS = "Funding Progress"
PORTFOLIO_TAB_RETURN_VS_INFLATION = "Return vs Inflation"
PORTFOLIO_TAB_ASSET_ALLOCATION = "Asset Allocation"
PORTFOLIO_TAB_TARGET_VS_ACTUAL = "Target vs Actual Allocation"
PORTFOLIO_SUBPAGES = [
    PORTFOLIO_TAB_PROGRESS,
    PORTFOLIO_TAB_RETURN_VS_INFLATION,
    PORTFOLIO_TAB_ASSET_ALLOCATION,
    "Holding Allocation",
    "Investment Triangle",
    "Portfolio Planning",
]
PORTFOLIO_SELECT_COLUMNS = (
    "id,name,slug,start_year,target_horizon_years_min,target_horizon_years_max,"
    "description,active,archived,display_order,created_at,updated_at"
)
SECTION_SUBPAGES = {
    SECTION_OVERVIEW: [
        "Net Worth",
        "Investment Income",
        "Return vs Inflation",
        "Investment Triangle",
        "Portfolio Triangles",
        "Portfolio Overview",
    ],
    SECTION_ACCOUNTS_TAX: [
        "Account Details",
        "Tax Benefit Details",
    ],
    SECTION_RESEARCH: [
        "Watchlist",
        "Comparison",
    ],
}
DASHBOARD_SECTIONS = [
    SECTION_OVERVIEW,
    SECTION_HOLDINGS,
    SECTION_ACCOUNTS_TAX,
    SECTION_ASSETS,
    SECTION_RESEARCH,
]


def get_setting(name: str, default: str | None = None) -> str | None:
    try:
        value = st.secrets.get(name)
    except Exception:
        value = None
    return value or os.getenv(name) or default


def supabase_url() -> str:
    url = get_setting("SUPABASE_URL")
    if not url:
        raise RuntimeError("Missing SUPABASE_URL.")
    return url.rstrip("/")


def supabase_anon_key() -> str:
    anon_key = get_setting("SUPABASE_ANON_KEY") or get_setting("SUPABASE_READ_KEY")
    if not anon_key:
        raise RuntimeError("Missing Supabase anon key. Set SUPABASE_ANON_KEY.")
    return anon_key


def supabase_auth_token() -> str | None:
    return st.session_state.get("supabase_access_token")


def supabase_headers(schema: str, access_token: str | None = None) -> dict[str, str]:
    anon_key = supabase_anon_key()
    bearer_token = access_token or anon_key
    return {
        "apikey": anon_key,
        "Authorization": f"Bearer {bearer_token}",
        "Accept-Profile": schema,
        "Content-Profile": schema,
    }


def sign_in_with_password(email: str, password: str) -> dict[str, Any]:
    anon_key = supabase_anon_key()
    response = requests.post(
        f"{supabase_url()}/auth/v1/token",
        params={"grant_type": "password"},
        headers={"apikey": anon_key, "Content-Type": "application/json"},
        json={"email": email, "password": password},
        timeout=30,
    )
    if response.status_code >= 400:
        raise RuntimeError("Email or password is incorrect.")

    payload = response.json()
    if not payload.get("access_token"):
        raise RuntimeError("Supabase Auth did not return an access token.")
    return payload


def require_supabase_auth() -> None:
    if supabase_auth_token():
        return

    st.subheader("Sign In")
    with st.form("supabase_auth"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")

    if submitted:
        if not email.strip() or not password:
            st.error("Email and password are required.")
        else:
            try:
                payload = sign_in_with_password(email.strip(), password)
            except RuntimeError as error:
                st.error(str(error))
            else:
                user = payload.get("user") or {}
                st.session_state["supabase_access_token"] = payload["access_token"]
                st.session_state["supabase_user_email"] = user.get("email") or email.strip()
                fetch_table.clear()
                st.rerun()

    st.stop()


def nav_options(portfolio_pages: list[str]) -> list[str]:
    return [*DASHBOARD_SECTIONS, *portfolio_pages]


def sidebar(portfolio_pages: list[str]) -> str:
    if st.session_state.get("dashboard_page") not in nav_options(portfolio_pages):
        st.session_state["dashboard_page"] = SECTION_HOLDINGS

    st.markdown(
        """
        <style>
        section[data-testid="stSidebar"] [data-testid="stSidebarContent"] {
            padding-top: 0.15rem !important;
        }
        section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
            padding-top: 0 !important;
        }
        .sidebar-title {
            margin: -2.2rem 0 0.9rem 0;
            padding: 0;
            font-size: 1.35rem;
            font-weight: 700;
            line-height: 1.15;
        }
        .sidebar-section-title {
            margin: 1.25rem 0 0.5rem 0;
            padding: 0;
            font-size: 1.02rem;
            font-weight: 700;
            letter-spacing: 0;
            color: inherit;
        }
        [data-testid="stSidebar"] div.stButton > button {
            justify-content: flex-start;
            text-align: left;
        }
        [data-testid="stSidebar"] div.stButton > button:disabled {
            opacity: 1;
        }
        .st-key-sidebar_auth_footer {
            margin-top: 1.25rem;
            width: 100%;
            padding: 0.75rem 0.85rem;
            border: 1px solid rgba(128, 128, 128, 0.22);
            border-radius: 0.5rem;
            background: rgba(255, 255, 255, 0.04);
        }
        .sidebar-account-label {
            font-size: 0.72rem;
            color: rgba(128, 128, 128, 0.95);
            margin-bottom: 0.1rem;
        }
        .sidebar-account-email {
            font-size: 0.86rem;
            font-weight: 500;
            line-height: 1.25;
            overflow-wrap: anywhere;
            margin-bottom: 0.45rem;
        }
        .st-key-sidebar_auth_footer div.stButton > button {
            width: auto;
            min-height: 2rem;
            padding: 0.2rem 0.6rem;
            font-size: 0.85rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.markdown('<div class="sidebar-title">Dashboard</div>', unsafe_allow_html=True)
        for section in DASHBOARD_SECTIONS:
            is_active = st.session_state["dashboard_page"] == section
            if st.button(
                section,
                key=f"nav_{section}",
                disabled=is_active,
                width="stretch",
                type="primary" if is_active else "secondary",
            ):
                st.session_state["dashboard_page"] = section
                st.rerun()
        st.markdown(
            f'<div class="sidebar-section-title">{escape(SECTION_PORTFOLIOS)}</div>',
            unsafe_allow_html=True,
        )
        for section in portfolio_pages:
            is_active = st.session_state["dashboard_page"] == section
            if st.button(
                section,
                key=f"nav_{section}",
                disabled=is_active,
                width="stretch",
                type="primary" if is_active else "secondary",
            ):
                st.session_state["dashboard_page"] = section
                st.rerun()
        with st.container(key="sidebar_auth_footer"):
            user_email = st.session_state.get("supabase_user_email")
            if user_email:
                st.markdown(
                    (
                        '<div class="sidebar-account-label">Signed in as</div>'
                        f'<div class="sidebar-account-email">{escape(user_email)}</div>'
                    ),
                    unsafe_allow_html=True,
                )
                if st.button("Sign out", key="sign_out"):
                    st.session_state.pop("supabase_access_token", None)
                    st.session_state.pop("supabase_user_email", None)
                    fetch_table.clear()
                    st.rerun()

    return st.session_state["dashboard_page"]


def fetch_complete_table(
    schema: str, table: str, params: tuple[tuple[str, str], ...], access_token: str,
) -> list[dict[str, Any]]:
    """Read every transaction page needed for account funding reconciliation."""
    rows: list[dict[str, Any]] = []
    while True:
        page = fetch_table(schema, table, calc.calculate_fetch_complete_table_page(params, rows), access_token)
        if not page:
            return rows
        rows.extend(page)


@st.cache_data(ttl=300)
def fetch_table(
    schema: str,
    table: str,
    params: tuple[tuple[str, str], ...],
    access_token: str | None = None,
) -> list[dict[str, Any]]:
    response = requests.get(
        f"{supabase_url()}/rest/v1/{table}",
        params=dict(params),
        headers=supabase_headers(schema, access_token),
        timeout=30,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Supabase read failed for {schema}.{table}: "
            f"{response.status_code} {response.text}"
        )
    return response.json()


def load_assets(price_schema: str) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "assets",
        (
            ("select", "symbol,name,asset_type,exchange,currency"),
            ("order", "symbol.asc"),
        ),
        supabase_auth_token(),
    )
    return pd.DataFrame(rows)


@st.cache_data(ttl=3600)
def load_tracked_market_symbols(price_schema: str) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "watchlist_symbols",
        (
            ("select", "symbol,name,asset_type,exchange,currency,yahoo_chart_symbol,twelve_data_symbol,manual_pe_ratio,manual_pe_updated_on,manual_pe_source,manual_pe_notes,manual_beta,manual_beta_updated_on,manual_beta_source,manual_beta_notes,active,notes,added_at,updated_at"),
            ("active", "eq.true"),
            ("order", "symbol.asc"),
        ),
        supabase_auth_token(),
    )
    return pd.DataFrame(rows)


def load_latest_quote_snapshots(price_schema: str) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "latest_asset_quote_snapshots",
        (
            ("select", "symbol,snapshot_date,latest_close,volume,average_volume,pe_ratio,beta,expense_ratio,nav,market_cap,source,fetched_at"),
            ("source", "eq.daily_prices_derived"),
            ("order", "symbol.asc"),
        ),
        supabase_auth_token(),
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "latest_close",
        "volume",
        "average_volume",
        "pe_ratio",
        "beta",
        "expense_ratio",
        "nav",
        "market_cap",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    frame["snapshot_date"] = pd.to_datetime(frame["snapshot_date"])
    return frame


def load_prices(price_schema: str, symbol: str, start_date: date) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "daily_prices",
        (
            ("select", "symbol,price_date,open,high,low,close,adjusted_close,volume,source,fetched_at"),
            ("symbol", f"eq.{symbol}"),
            ("price_date", f"gte.{start_date.isoformat()}"),
            ("order", "price_date.asc"),
        ),
        supabase_auth_token(),
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    frame["price_date"] = pd.to_datetime(frame["price_date"])
    for column in ["open", "high", "low", "close", "adjusted_close", "volume"]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    return frame


def load_portfolios(portfolio_schema: str) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_table(
        portfolio_schema,
        "portfolios",
        (
            ("select", PORTFOLIO_SELECT_COLUMNS),
            ("active", "eq.true"),
            ("archived", "eq.false"),
            ("order", "display_order.asc,name.asc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    for column in [
        "id",
        "start_year",
        "target_horizon_years_min",
        "target_horizon_years_max",
        "display_order",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    return frame


def load_transactions(portfolio_schema: str, symbol: str | None = None) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    params: list[tuple[str, str]] = [
        ("select", "id,symbol,account_id,transaction_date,transaction_type,quantity,price,fees,currency,notes,created_at"),
        ("order", "transaction_date.desc"),
    ]
    if symbol:
        params.append(("symbol", f"eq.{symbol}"))

    rows = fetch_table(portfolio_schema, "transactions", tuple(params), access_token)
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in ["quantity", "price", "fees"]:
        frame[column] = calc.numeric_column(column, frame)
    frame["transaction_date"] = pd.to_datetime(frame["transaction_date"])
    return frame


def load_holdings(portfolio_schema: str, symbol: str | None = None) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    params: list[tuple[str, str]] = [
        ("select", "symbol,account_id,account_name,bought_quantity,sold_quantity,net_quantity,weighted_average_cost,currency"),
        ("order", "symbol.asc"),
    ]
    if symbol:
        params.append(("symbol", f"eq.{symbol}"))

    rows = fetch_table(portfolio_schema, "holdings", tuple(params), access_token)
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "bought_quantity",
        "sold_quantity",
        "net_quantity",
        "weighted_average_cost",
    ]:
        frame[column] = calc.numeric_column(column, frame)
    return frame


def load_asset_allocation_plans(
    portfolio_schema: str,
    portfolio_id: int | None = None,
) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    params: list[tuple[str, str]] = [
        (
            "select",
            "id,portfolio_id,cash,savings_account,money_market,gic,redeemable_gic,"
            "equity_index,equity,short_bond,intermediate_bond,long_bond,real_estate,"
            "gold,commodity,crypto,alternative,other,notes,created_at,updated_at",
        ),
        ("order", "portfolio_id.asc"),
    ]
    if portfolio_id is not None:
        params.append(("portfolio_id", f"eq.{portfolio_id}"))

    rows = fetch_table(
        portfolio_schema,
        "asset_allocation_plans",
        tuple(params),
        access_token,
    )
    frame = pd.DataFrame(rows)
    asset_columns = list(PORTFOLIO_ASSET_TYPES.keys())
    for column in ["id", "portfolio_id", *asset_columns]:
        if column not in frame:
            frame[column] = pd.Series(dtype="object")
        frame[column] = calc.numeric_column(column, frame)
    if "notes" not in frame:
        frame["notes"] = pd.Series(dtype="object")
    return frame


def load_portfolio_preference_targets(
    portfolio_schema: str,
    portfolio_id: int | None = None,
) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    params: list[tuple[str, str]] = [
        (
            "select",
            "id,portfolio_id,target_risk_score,target_liquidity_score,"
            "target_return_score,notes,created_at,updated_at",
        ),
        ("order", "portfolio_id.asc"),
    ]
    if portfolio_id is not None:
        params.append(("portfolio_id", f"eq.{portfolio_id}"))

    rows = fetch_table(
        portfolio_schema,
        "portfolio_preference_targets",
        tuple(params),
        access_token,
    )
    frame = pd.DataFrame(rows)
    for column in [
        "id",
        "portfolio_id",
        "target_risk_score",
        "target_liquidity_score",
        "target_return_score",
    ]:
        if column not in frame:
            frame[column] = pd.Series(dtype="object")
        frame[column] = calc.numeric_column(column, frame)
    if "notes" not in frame:
        frame["notes"] = pd.Series(dtype="object")
    return frame


@st.cache_data(ttl=3600)
def load_monthly_snapshots(portfolio_schema: str) -> pd.DataFrame:
    """Read overview snapshots only; public deployments never write snapshots."""
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_table(
        portfolio_schema,
        "monthly_snapshots",
        (
            (
                "select",
                "snapshot_month,month_end_date,net_worth,principal_value",
            ),
            ("snapshot_scope", "eq.overview"),
            ("portfolio_id", "is.null"),
            ("order", "snapshot_month.asc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    for column in ["net_worth", "principal_value"]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    for column in ["snapshot_month", "month_end_date"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return frame


def load_accounts(portfolio_schema: str) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_complete_table(
        portfolio_schema,
        "account_current_balances",
        (
            (
                "select",
                "id,account_name,institution,account_type,currency,current_interest_rate,"
                "cash_balance,holdings_market_value,current_balance,notes,created_at,is_paper_trading",
            ),
            ("order", "account_name.asc,id.asc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "id",
        "current_interest_rate",
        "cash_balance",
        "holdings_market_value",
        "current_balance",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    if "created_at" in frame:
        frame["created_at"] = pd.to_datetime(frame["created_at"], errors="coerce")
    return frame


def load_registered_account_room_status(portfolio_schema: str) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_table(
        portfolio_schema,
        "registered_account_room_status",
        (
            (
                "select",
                "wrapper_type,total_room,used_room,remaining_room,overused_room,"
                "used_pct,remaining_pct,account_count,protected_balance,notes,"
                "created_at,updated_at",
            ),
            ("order", "wrapper_type.asc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "total_room",
        "used_room",
        "remaining_room",
        "overused_room",
        "used_pct",
        "remaining_pct",
        "account_count",
        "protected_balance",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    for column in ["created_at", "updated_at"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    transactions = pd.DataFrame(fetch_complete_table(
        portfolio_schema, "transactions",
        (("select", "id,account_id,source_transaction_id,transaction_date,transaction_type,"
          "cash_amount,quantity,price,principal_amount,interest_amount,currency"),
         ("order", "id.asc")), access_token,
    ))
    frame, audit = calculate_registered_room_status(
        frame, load_accounts(portfolio_schema), transactions,
        as_of=datetime.now(VANCOUVER_TZ).date(),
    )
    frame.attrs["room_audit"] = audit
    return frame


def load_holding_current_values(portfolio_schema: str) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_table(
        portfolio_schema,
        "holding_current_values",
        (
            (
                "select",
                "id,portfolio_id,portfolio_name,asset_id,asset_name,ticker,asset_type,"
                "valuation_method,market_symbol,holding_name,net_quantity,book_value,"
                "weighted_average_cost,market_price,current_value,currency,start_date,"
                "maturity_date,interest_rate,interest_rate_type,compounding_frequency,"
                "principal_amount,maturity_value,closed_on,auto_accrue_interest,"
                "risk_score,liquidity_score,return_score,expected_return_rate,"
                "volatility_rate,matured_principal,accrued_interest,"
                "expected_maturity_value,notes,active,archived,display_order,"
                "created_at,updated_at",
            ),
            ("order", "portfolio_name.asc,display_order.asc,asset_name.asc,holding_name.asc,id.asc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "id",
        "portfolio_id",
        "asset_id",
        "net_quantity",
        "book_value",
        "principal_value",
        "weighted_average_cost",
        "market_price",
        "current_value",
        "interest_rate",
        "principal_amount",
        "maturity_value",
        "risk_score",
        "liquidity_score",
        "return_score",
        "expected_return_rate",
        "volatility_rate",
        "matured_principal",
        "accrued_interest",
        "expected_maturity_value",
        "display_order",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    for column in [
        "start_date",
        "maturity_date",
        "closed_on",
        "created_at",
        "updated_at",
    ]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return frame


def load_fund_yields(price_schema: str, symbol: str, start_date: date) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "fund_yields",
        (
            ("select", "symbol,metric_date,twelve_month_trailing_yield,annualized_distribution_yield,gross_yield,source,fetched_at"),
            ("symbol", f"eq.{symbol}"),
            ("metric_date", f"gte.{start_date.isoformat()}"),
            ("order", "metric_date.asc"),
        ),
        supabase_auth_token(),
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    frame["metric_date"] = pd.to_datetime(frame["metric_date"])
    for column in [
        "twelve_month_trailing_yield",
        "annualized_distribution_yield",
        "gross_yield",
    ]:
        frame[column] = calc.numeric_column(column, frame)
    return frame


def load_fund_distributions(price_schema: str, symbol: str) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "fund_distributions",
        (
            ("select", "symbol,ex_dividend_date,record_date,payment_date,payment_amount,distribution_period,source,fetched_at"),
            ("symbol", f"eq.{symbol}"),
            ("order", "ex_dividend_date.desc"),
        ),
        supabase_auth_token(),
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in ["ex_dividend_date", "record_date", "payment_date"]:
        frame[column] = pd.to_datetime(frame[column])
    frame["payment_amount"] = calc.calculate_load_fund_distributions_frame_payment_amount(frame)
    return frame


@st.cache_data(ttl=3600)
def load_canada_inflation(price_schema: str) -> pd.DataFrame:
    rows = fetch_table(
        price_schema,
        "canada_inflation",
        (
            (
                "select",
                "observation_month,inflation_rate,source,notes,created_at,updated_at",
            ),
            ("order", "observation_month.desc"),
        ),
        supabase_auth_token(),
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    if "observation_month" in frame:
        frame["observation_month"] = pd.to_datetime(
            frame["observation_month"],
            errors="coerce",
        )
    if "inflation_rate" in frame:
        frame["inflation_rate"] = calc.calculate_load_canada_inflation_frame_inflation_rate(frame)
    for column in ["created_at", "updated_at"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return frame


def load_holding_transactions_current(portfolio_schema: str) -> pd.DataFrame:
    access_token = supabase_auth_token()
    if not access_token:
        raise RuntimeError("Sign in before reading portfolio data.")

    rows = fetch_complete_table(
        portfolio_schema,
        "transactions",
        (
            (
                "select",
                "id,account_id,source_transaction_id,holding_id,transaction_type,quantity,price,fees,cash_amount,"
                "principal_amount,interest_amount,income_amount",
            ),
            ("order", "transaction_date.desc,id.desc"),
        ),
        access_token,
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame

    for column in [
        "id",
        "holding_id",
        "quantity",
        "price",
        "fees",
        "cash_amount",
        "principal_amount",
        "interest_amount",
        "income_amount",
    ]:
        if column in frame:
            frame[column] = calc.numeric_column(column, frame)
    return frame


def asset_type_label(asset_type: Any) -> str:
    if asset_type is None or pd.isna(asset_type):
        return "Unknown"
    return PORTFOLIO_ASSET_TYPES.get(str(asset_type), str(asset_type))


def is_dark_theme() -> bool:
    try:
        theme_type = st.context.theme.get("type")
    except Exception:
        theme_type = None
    return (theme_type or st.get_option("theme.base")) != "light"


def chart_palette() -> dict[str, str]:
    if is_dark_theme():
        return {
            "actual": "#60a5fa",
            "average_cost": "#f87171",
            "cost_basis": "#fbbf24",
            "target_growth": "#22c55e",
            "comfort_area": "#64748b",
            "comfort_label": "#cbd5e1",
            "ema8": "#a78bfa",
            "ema20": "#2dd4bf",
            "ema50": "#facc15",
            "ema100": "#fb923c",
            "ema200": "#e879f9",
        }
    return {
        "actual": "#2563eb",
        "average_cost": "#dc2626",
        "cost_basis": "#d97706",
        "target_growth": "#16a34a",
        "comfort_area": "#64748b",
        "comfort_label": "#111827",
        "ema8": "#7c3aed",
        "ema20": "#0f766e",
        "ema50": "#ca8a04",
        "ema100": "#ea580c",
        "ema200": "#c026d3",
    }


def chart_legend(items: list[tuple[str, str]]) -> None:
    text_color = "#f9fafb" if is_dark_theme() else "#111827"
    legend_items = "".join(
        f"""
        <div style="
            display: flex;
            align-items: center;
            gap: 0.4rem;
            min-height: 1.25rem;
            margin: 0;
            color: {text_color};
            font-size: 0.85rem;
            line-height: 1.2;
            white-space: nowrap;
        ">
            <div style="
                flex: 0 0 auto;
                width: 1.4rem;
                height: 0.2rem;
                border-radius: 999px;
                background: {escape(color)};
            "></div>
            <div style="line-height: 1.2;">{escape(label)}</div>
        </div>
        """
        for label, color in items
    )
    st.markdown(
        f"""
        <div style="
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: center;
            gap: 0.45rem 1rem;
            line-height: 1.2;
            margin: -0.35rem 0 0.75rem 0;
        ">{legend_items}</div>
        """,
        unsafe_allow_html=True,
    )


def bottom_chart_legend() -> alt.Legend:
    return alt.Legend(orient="bottom", direction="horizontal")


def categorical_chart_colors() -> list[str]:
    if is_dark_theme():
        return [
            "#60a5fa",
            "#22c55e",
            "#f59e0b",
            "#f87171",
            "#a78bfa",
            "#2dd4bf",
            "#fb7185",
            "#c084fc",
            "#facc15",
            "#38bdf8",
        ]
    return [
        "#2563eb",
        "#16a34a",
        "#d97706",
        "#dc2626",
        "#7c3aed",
        "#0f766e",
        "#db2777",
        "#9333ea",
        "#ca8a04",
        "#0284c7",
    ]


def label_color_map(labels: list[str]) -> dict[str, str]:
    palette = categorical_chart_colors()
    return calc.allocation_label_colors(labels, palette)


def render_total_gain_rate_donut(gain_rate: float | None) -> None:
    st.subheader("Total Gain Rate")
    if gain_rate is None:
        st.info("Total gain rate is not available yet.")
        return

    palette = chart_palette()
    gain_color = palette["target_growth"] if gain_rate >= 0 else palette["average_cost"]
    remainder_color = "rgba(148, 163, 184, 0.28)"
    ring_fill = calc.calculate_total_gain_rate_donut_ring_fill(gain_rate)
    chart_data = calc.calculate_total_gain_rate_donut_chart_data_2(ring_fill)
    text_color = "#f9fafb" if is_dark_theme() else "#111827"
    chart = (
        alt.Chart(chart_data)
        .mark_arc(innerRadius=58, outerRadius=82)
        .encode(
            theta=alt.Theta("Value:Q", stack=True),
            color=alt.Color(
                "Segment:N",
                scale=alt.Scale(
                    domain=["Total Gain Rate", "Remaining"],
                    range=[gain_color, remainder_color],
                ),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("Segment:N", title="Metric"),
                alt.Tooltip("Value:Q", title="Ring share", format=".0%"),
            ],
        )
    )
    label = (
        alt.Chart(pd.DataFrame([{"label": f"{gain_rate:.2%}"}]))
        .mark_text(size=24, fontWeight="bold", color=text_color)
        .encode(text="label:N")
    )
    st.altair_chart((chart + label).properties(height=210), width="stretch")


def render_position_total_value_chart(
    prices: pd.DataFrame,
    transactions: pd.DataFrame,
    target_cagr: float,
) -> None:
    position_data = position_value_data(prices, transactions, target_cagr)
    if position_data.empty:
        return

    palette = chart_palette()
    target_value_label = f"Target Value ({target_cagr:.1%} CAGR)"

    chart = alt.layer(
        alt.Chart(position_data)
        .mark_area(color=palette["comfort_area"], opacity=0.22)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y(
                "Comfort Zone Low:Q",
                title="Value (CAD)",
                scale=alt.Scale(zero=False),
            ),
            y2="Comfort Zone High:Q",
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip(
                    "Comfort Zone Low:Q",
                    title="Comfort Zone -10%",
                    format=",.2f",
                ),
                alt.Tooltip(
                    "Comfort Zone High:Q",
                    title="Comfort Zone +10%",
                    format=",.2f",
                ),
            ],
        ),
        alt.Chart(position_data)
        .mark_line(color=palette["target_growth"], strokeDash=[7, 5], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y(
                "Target Value:Q",
                title="Value (CAD)",
                scale=alt.Scale(zero=False),
            ),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Target Value:Q", title=target_value_label, format=",.2f"),
            ],
        ),
        alt.Chart(position_data)
        .mark_line(
            color=palette["cost_basis"],
            interpolate="step-after",
            strokeWidth=2,
        )
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y(
                "Cost Basis:Q",
                title="Value (CAD)",
                scale=alt.Scale(zero=False),
            ),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Cost Basis:Q", title="Principal Value", format=",.2f"),
            ],
        ),
        alt.Chart(position_data)
        .mark_line(color=palette["actual"], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y(
                "Market Value:Q",
                title="Value (CAD)",
                scale=alt.Scale(zero=False),
            ),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Market Value:Q", title="Market Value", format=",.2f"),
            ],
        ),
    ).resolve_scale(y="shared").properties(height=420)

    st.subheader("My VFV Position Value")
    st.altair_chart(chart, width="stretch")
    chart_legend(
        [
            ("Market Value", palette["actual"]),
            (target_value_label, palette["target_growth"]),
            ("Principal Value", palette["cost_basis"]),
            ("Comfort Zone (+/-10%)", palette["comfort_label"]),
        ]
    )


def render_position_value_chart(
    prices: pd.DataFrame,
    transactions: pd.DataFrame,
    target_cagr: float,
) -> None:
    position_data = position_value_data(prices, transactions, target_cagr)
    if position_data.empty:
        return

    palette = chart_palette()
    target_growth_label = f"Target Growth ({target_cagr:.1%} CAGR)"
    chart = alt.layer(
        alt.Chart(position_data)
        .mark_area(color=palette["comfort_area"], opacity=0.22)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y(
                "Comfort Zone Low Growth:Q",
                title="Growth (CAD)",
                scale=alt.Scale(zero=False),
            ),
            y2="Comfort Zone High Growth:Q",
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip(
                    "Comfort Zone Low Growth:Q",
                    title="Comfort Zone -10%",
                    format=",.2f",
                ),
                alt.Tooltip(
                    "Comfort Zone High Growth:Q",
                    title="Comfort Zone +10%",
                    format=",.2f",
                ),
            ],
        ),
        alt.Chart(position_data)
        .mark_line(color=palette["target_growth"], strokeDash=[7, 5], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y("Target Growth:Q", title="Growth (CAD)", scale=alt.Scale(zero=False)),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Target Growth:Q", title=target_growth_label, format=",.2f"),
            ],
        ),
        alt.Chart(position_data)
        .mark_line(color=palette["actual"], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y("Actual Growth:Q", title="Growth (CAD)", scale=alt.Scale(zero=False)),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Actual Growth:Q", title="Actual Growth", format=",.2f"),
            ],
        ),
    ).resolve_scale(y="shared").properties(height=420)

    st.subheader("My VFV Growth")
    st.altair_chart(chart, width="stretch")
    chart_legend(
        [
            ("Actual Growth", palette["actual"]),
            (target_growth_label, palette["target_growth"]),
            ("Comfort Zone (+/-10%)", palette["comfort_label"]),
        ]
    )


def render_price_vs_cost_chart(
    prices: pd.DataFrame,
    average_cost: float | None,
    transactions: pd.DataFrame,
    ema_prices: pd.DataFrame | None = None,
) -> None:
    palette = chart_palette()
    chart_data = prices[["price_date", "close"]].rename(
        columns={"price_date": "Date", "close": "Price"}
    )
    layers = []
    layers.append(
        alt.Chart(chart_data)
        .mark_line(color=palette["actual"], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y("Price:Q", title="Price (CAD)", scale=alt.Scale(zero=False)),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Price:Q", title="Market Price", format=",.2f"),
            ],
        )
    )

    ema_data = latest_ema_data(ema_prices if ema_prices is not None else prices)
    ema_color = alt.Color(
        "Indicator:N",
        scale=alt.Scale(
            domain=[f"EMA{period}" for period in EMA_PERIODS],
            range=[palette[f"ema{period}"] for period in EMA_PERIODS],
        ),
        legend=None,
    )
    if not ema_data.empty:
        layers.append(
            alt.Chart(ema_data)
            .mark_rule(strokeWidth=1.8, strokeDash=[5, 4])
            .encode(
                y=alt.Y("Value:Q", scale=alt.Scale(zero=False)),
                color=ema_color,
                tooltip=[
                    alt.Tooltip("Indicator:N", title="Indicator"),
                    alt.Tooltip("Value:Q", title="Latest EMA", format=",.2f"),
                    alt.Tooltip("Date:T", title="As of"),
                ],
            )
        )
        layers.append(
            alt.Chart(ema_data)
            .mark_text(
                align="right",
                baseline="bottom",
                dx=-6,
                dy=-5,
                fontSize=11,
                fontWeight="bold",
            )
            .encode(
                x=alt.X("Date:T", title="Date"),
                y=alt.Y("Value:Q", scale=alt.Scale(zero=False)),
                text="Label:N",
                color=ema_color,
            )
        )

    if average_cost is not None:
        layers.append(
            alt.Chart(pd.DataFrame({"Average Cost Basis": [average_cost]}))
            .mark_rule(color=palette["average_cost"], strokeWidth=2)
            .encode(
                y=alt.Y("Average Cost Basis:Q", scale=alt.Scale(zero=False)),
                tooltip=[
                    alt.Tooltip(
                        "Average Cost Basis:Q",
                        title="Average Cost Basis",
                        format=",.2f",
                    )
                ],
            )
        )
        cost_label = calc.calculate_price_vs_cost_chart_cost_label(average_cost, chart_data)
        layers.append(
            alt.Chart(cost_label)
            .mark_text(
                align="right",
                baseline="bottom",
                dx=-6,
                dy=-4,
                fontSize=12,
                fontWeight="bold",
                color=palette["average_cost"],
            )
            .encode(
                x=alt.X("Date:T", title="Date"),
                y=alt.Y("Average Cost Basis:Q", scale=alt.Scale(zero=False)),
                text="Label:N",
            )
        )

    buys = calc.select_price_vs_cost_chart_buys(transactions)
    if not buys.empty:
        buys = buys.rename(
            columns={
                "transaction_date": "Date",
                "price": "Purchase price",
                "quantity": "Quantity",
            }
        )
        buys["Price Label"] = buys["Purchase price"].map(lambda value: f"{value:,.2f}")
        layers.append(
            alt.Chart(buys)
            .mark_circle(size=95, color="#f97316", opacity=0.9)
            .encode(
                x=alt.X("Date:T", title=None),
                y=alt.Y("Purchase price:Q", scale=alt.Scale(zero=False)),
                tooltip=[
                    alt.Tooltip("Date:T", title="Purchase date"),
                    alt.Tooltip("Purchase price:Q", title="Purchase price", format=",.2f"),
                    alt.Tooltip("Quantity:Q", title="Quantity", format=",.4f"),
                    alt.Tooltip("currency:N", title="Currency"),
                    alt.Tooltip("notes:N", title="Notes"),
                ],
            )
        )
        layers.append(
            alt.Chart(buys)
            .mark_text(
                align="center",
                baseline="bottom",
                dy=-10,
                fontSize=11,
                fontWeight="bold",
                color="#f97316",
            )
            .encode(
                x=alt.X("Date:T", title=None),
                y=alt.Y("Purchase price:Q", scale=alt.Scale(zero=False)),
                text="Price Label:N",
            )
        )

    st.subheader("VFV Price vs My Average Cost Basis")
    st.altair_chart(
        alt.layer(*layers).resolve_scale(y="shared").properties(height=420),
        width="stretch",
    )
    legend_items = [("Market Price", palette["actual"])]
    ema_indicators = set(ema_data["Indicator"]) if not ema_data.empty else set()
    for period in EMA_PERIODS:
        if f"EMA{period}" in ema_indicators:
            legend_items.append((f"EMA{period}", palette[f"ema{period}"]))
    if average_cost is not None:
        legend_items.append(("Average Cost Basis", palette["average_cost"]))
    if not transactions.empty:
        legend_items.append(("Purchases", "#f97316"))
    chart_legend(legend_items)


def format_optional_int(value: Any) -> str:
    if value is None or pd.isna(value):
        return "Not available"
    return f"{float(value):,.0f}"


def format_year(value: Any) -> str:
    if value is None or pd.isna(value):
        return "Not available"
    return f"{int(value)}"


def render_portfolio_metadata_summary(portfolio: pd.Series) -> None:
    description = portfolio.get("description")
    if isinstance(description, str) and description.strip():
        st.caption(description.strip())

    col1, col2, col3 = st.columns(3)
    col1.metric("Start", format_year(portfolio.get("start_year")))
    col2.metric(
        "Horizon",
        compact_horizon_label(
            portfolio.get("target_horizon_years_min"),
            portfolio.get("target_horizon_years_max"),
        ),
    )
    col3.metric("Status", portfolio_status_label(portfolio))


def format_optional_number(value: Any, decimals: int = 2) -> str:
    if value is None or pd.isna(value):
        return "Not available"
    return f"{float(value):,.{decimals}f}"


def format_optional_date(value: Any) -> str:
    if value is None or pd.isna(value):
        return "date not recorded"
    return pd.to_datetime(value).date().isoformat()


def has_optional_date(value: Any) -> bool:
    return value is not None and not pd.isna(value)


def render_metric_with_update_date(
    container: Any,
    label: str,
    raw_value: Any,
    updated_on: Any,
) -> None:
    if raw_value is None or pd.isna(raw_value):
        container.metric(label, "N/A")
        return

    value = format_optional_number(raw_value)
    if has_optional_date(updated_on):
        container.metric(label, value, format_optional_date(updated_on))
        return

    container.metric(label, value)


def render_market_price_chart(symbol: str, prices: pd.DataFrame) -> None:
    if prices.empty:
        st.info(f"No price history found for {symbol}.")
        return

    palette = chart_palette()
    chart_data = prices[["price_date", "close"]].rename(
        columns={"price_date": "Date", "close": "Price"}
    )
    layers = [
        alt.Chart(chart_data)
        .mark_line(color=palette["actual"], strokeWidth=2.5)
        .encode(
            x=alt.X("Date:T", title="Date"),
            y=alt.Y("Price:Q", title="Price (CAD)", scale=alt.Scale(zero=False)),
            tooltip=[
                alt.Tooltip("Date:T", title="Date"),
                alt.Tooltip("Price:Q", title="Market Price", format=",.2f"),
            ],
        )
    ]

    ema_data = latest_ema_data(prices)
    ema_color = alt.Color(
        "Indicator:N",
        scale=alt.Scale(
            domain=[f"EMA{period}" for period in EMA_PERIODS],
            range=[palette[f"ema{period}"] for period in EMA_PERIODS],
        ),
        legend=None,
    )
    if not ema_data.empty:
        layers.append(
            alt.Chart(ema_data)
            .mark_rule(strokeWidth=1.8, strokeDash=[5, 4])
            .encode(
                y=alt.Y("Value:Q", scale=alt.Scale(zero=False)),
                color=ema_color,
                tooltip=[
                    alt.Tooltip("Indicator:N", title="Indicator"),
                    alt.Tooltip("Value:Q", title="Latest EMA", format=",.2f"),
                    alt.Tooltip("Date:T", title="As of"),
                ],
            )
        )
        layers.append(
            alt.Chart(ema_data)
            .mark_text(
                align="right",
                baseline="bottom",
                dx=-6,
                dy=-5,
                fontSize=11,
                fontWeight="bold",
            )
            .encode(
                x=alt.X("Date:T", title="Date"),
                y=alt.Y("Value:Q", scale=alt.Scale(zero=False)),
                text="Label:N",
                color=ema_color,
            )
        )

    st.subheader(f"{symbol} Price")
    st.altair_chart(
        alt.layer(*layers).resolve_scale(y="shared").properties(height=420),
        width="stretch",
    )
    legend_items = [("Market Price", palette["actual"])]
    ema_indicators = set(ema_data["Indicator"]) if not ema_data.empty else set()
    for period in EMA_PERIODS:
        if f"EMA{period}" in ema_indicators:
            legend_items.append((f"EMA{period}", palette[f"ema{period}"]))
    chart_legend(legend_items)


def render_average_volume_chart(
    symbol: str,
    prices: pd.DataFrame,
    window: int = 20,
) -> None:
    if prices.empty or "volume" not in prices:
        return

    chart_data = (
        prices[["price_date", "volume"]]
        .dropna()
        .sort_values("price_date")
        .rename(columns={"price_date": "Date", "volume": "Volume"})
    )
    if chart_data.empty:
        return

    chart_data["Average Volume"] = (
        calc.calculate_average_volume_chart_chart_data_average_volume(chart_data, window)
    )
    base = alt.Chart(chart_data).encode(
        x=alt.X("Date:T", title="Date"),
        tooltip=[
            alt.Tooltip("Date:T", title="Date"),
            alt.Tooltip("Volume:Q", title="Daily Volume", format=",.0f"),
            alt.Tooltip(
                "Average Volume:Q",
                title=f"{window}-Day Avg Volume",
                format=",.0f",
            ),
        ],
    )
    daily_bars = (
        base.mark_bar(color="#93c5fd", opacity=0.45)
        .encode(
            y=alt.Y("Volume:Q", title="Volume (units)", scale=alt.Scale(zero=False))
        )
    )
    average_line = (
        base.mark_line(color="#0f766e", strokeWidth=2.6)
        .encode(y=alt.Y("Average Volume:Q", title="Volume (units)"))
    )
    st.subheader(f"{symbol} Volume")
    st.altair_chart(
        alt.layer(daily_bars, average_line).resolve_scale(y="shared").properties(height=300),
        width="stretch",
    )
    chart_legend(
        [
            ("Daily Volume", "#93c5fd"),
            (f"{window}-Day Avg Volume", "#0f766e"),
        ]
    )


def comparison_price_data(
    price_schema: str,
    symbols: list[str],
    start_date: date,
    mode: str,
    rolling_window: int,
) -> pd.DataFrame:
    frames = []
    for symbol in symbols:
        prices = load_prices(price_schema, symbol, start_date)
        if prices.empty:
            continue
        prices = prices[["price_date", "close"]].dropna().sort_values("price_date")
        if prices.empty:
            continue

        prices = prices.rename(columns={"price_date": "Date", "close": "Close"})
        prices["Symbol"] = symbol
        if mode == "Normalized":
            base_price = float(prices.iloc[0]["Close"])
            if not base_price:
                continue
            prices["Value"] = calc.normalized_close_index(base_price, prices)
        elif mode == "Price":
            prices["Value"] = prices["Close"]
        elif mode == "Drawdown":
            prices["Value"] = calc.drawdown_percent(prices)
        elif mode == "Rolling Return":
            prices["Value"] = calc.rolling_return_percent(prices, rolling_window)
        elif mode == "Rolling Volatility":
            prices["Value"] = (
                calc.annualized_volatility_percent(prices, rolling_window)
            )
        prices = prices.dropna(subset=["Value"])
        if prices.empty:
            continue
        frames.append(prices)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def comparison_volume_data(
    price_schema: str,
    tracked: pd.DataFrame,
    symbols: list[str],
    start_date: date,
    mode: str,
) -> pd.DataFrame:
    frames = []
    for symbol in symbols:
        prices = load_prices(price_schema, symbol, start_date)
        if prices.empty or "volume" not in prices:
            continue
        required_columns = ["price_date", "open", "high", "low", "close", "volume"]
        prices = calc.select_comparison_volume_data_prices(prices, required_columns)
        prices = prices.dropna(subset=["price_date", "volume"]).sort_values("price_date")
        if prices.empty:
            continue

        prices = prices.rename(columns={"price_date": "Date", "volume": "Volume"})
        prices["Symbol"] = symbol
        if mode == "Average USD Volume":
            metadata_match = calc.select_comparison_volume_data_metadata_match(symbol, tracked)
            currency = (
                metadata_match.iloc[0].get("currency")
                if not metadata_match.empty
                else "USD"
            )
            fx_rate = fetch_fx_rate_to_usd(currency)
            if fx_rate is None:
                continue
            ohlc_columns = [
                column for column in ["open", "high", "low", "close"] if column in prices
            ]
            prices["Average Price"] = calc.calculate_comparison_volume_data_prices_average_price(ohlc_columns, prices)
            prices["USD Dollar Volume"] = calc.calculate_comparison_volume_data_prices_usd_dollar_volume(fx_rate, prices)
            prices["Value"] = calc.average_usd_volume(prices)
        else:
            prices["Value"] = (
                calc.volume_comparison_values(mode, prices)
            )
        frames.append(prices)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


@st.cache_data(ttl=3600)
def fetch_fx_rate_to_usd(currency: str | None) -> float | None:
    currency_code = (currency or "USD").strip().upper()
    if currency_code == "USD":
        return 1.0

    response = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{currency_code}USD=X",
        params={"range": "5d", "interval": "1d"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=10,
    )
    if response.status_code >= 400:
        return None

    payload = response.json()
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return None

    close_values = (
        ((results[0].get("indicators") or {}).get("quote") or [{}])[0].get("close")
        or []
    )
    rates = calc.calculate_fetch_fx_rate_to_usd_rates(close_values)
    if rates.empty:
        return None
    return float(rates.iloc[-1])


def comparison_axis_title(mode: str, rolling_window: int) -> str:
    if mode == "Normalized":
        return "Indexed Growth (Start = 100)"
    if mode == "Price":
        return "Price (CAD)"
    if mode == "Volume":
        return "Volume (units)"
    if mode == "Average Volume":
        return "20-Day Average Volume (units)"
    if mode == "Average USD Volume":
        return "20-Day Average USD Volume"
    if mode == "PE":
        return "PE"
    if mode == "Beta":
        return "Beta"
    if mode == "Drawdown":
        return "Drawdown (%)"
    if mode == "Rolling Return":
        return f"{rolling_window}-Day Rolling Return (%)"
    return f"{rolling_window}-Day Annualized Volatility (%)"


def render_research_comparison_page(price_schema: str) -> None:
    try:
        tracked = load_tracked_market_symbols(price_schema)
        quote_snapshots = load_latest_quote_snapshots(price_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    if tracked.empty:
        st.warning("No tracked market symbols found.")
        return

    tracked = tracked.sort_values("symbol")
    symbols = tracked["symbol"].dropna().astype(str).tolist()
    default_symbols = [
        symbol
        for symbol in ["QQC.TO", "XEQT.TO", "VFV.TO"]
        if symbol in set(symbols)
    ]

    controls_col1, controls_col2, controls_col3 = st.columns([2, 1, 1])
    with controls_col1:
        selected_symbols = st.multiselect(
            "Compare",
            symbols,
            default=default_symbols,
        )
    with controls_col2:
        history_window_label = st.selectbox(
            "History window",
            list(HISTORY_WINDOW_OPTIONS.keys()),
            index=list(HISTORY_WINDOW_OPTIONS.keys()).index("1 Year"),
            key="research_comparison_history",
        )
    with controls_col3:
        mode = st.selectbox(
            "Mode",
            [
                "Normalized",
                "Price",
                "Volume",
                "Average Volume",
                "Average USD Volume",
                "PE",
                "Beta",
                "Drawdown",
                "Rolling Return",
                "Rolling Volatility",
            ],
            key="research_comparison_mode",
        )

    if calc.item_count(selected_symbols) < 2:
        st.info("Select at least two symbols to compare.")
        return

    rolling_window = 20
    if mode in {"Rolling Return", "Rolling Volatility"}:
        rolling_window = st.number_input(
            "Rolling window",
            min_value=5,
            max_value=252,
            value=20,
            step=5,
            key="research_comparison_rolling_window",
        )

    lookback_days = HISTORY_WINDOW_OPTIONS[history_window_label]
    start_date = (
        calc.calculate_research_comparison_page_start_date(lookback_days)
    )

    try:
        if mode in {"Volume", "Average Volume", "Average USD Volume"}:
            chart_data = comparison_volume_data(
                price_schema,
                tracked,
                selected_symbols,
                start_date,
                mode,
            )
        elif mode in {"PE", "Beta"}:
            chart_data = latest_comparison_metrics(
                tracked,
                quote_snapshots,
                selected_symbols,
                mode,
            )
        else:
            chart_data = comparison_price_data(
                price_schema,
                selected_symbols,
                start_date,
                mode,
                int(rolling_window),
            )
    except RuntimeError as error:
        st.error(str(error))
        return

    if chart_data.empty:
        st.info("No comparable price history found for the selected symbols.")
        return

    y_title = comparison_axis_title(mode, int(rolling_window))
    st.subheader(f"{mode} Comparison")
    if mode in {"PE", "Beta"}:
        chart = (
            alt.Chart(chart_data)
            .mark_bar(size=38)
            .encode(
                x=alt.X("Symbol:N", title=None, sort="-y"),
                y=alt.Y("Value:Q", title=y_title),
                color=alt.Color("Symbol:N", title=None, legend=None),
                tooltip=[
                    alt.Tooltip("Symbol:N", title="Symbol"),
                    alt.Tooltip("Value:Q", title=y_title, format=",.2f"),
                ],
            )
            .properties(height=420)
        )
    else:
        tooltip = [
            alt.Tooltip("Date:T", title="Date"),
            alt.Tooltip("Symbol:N", title="Symbol"),
            alt.Tooltip("Value:Q", title=y_title, format=",.2f"),
        ]
        if "Close" in chart_data:
            tooltip.insert(2, alt.Tooltip("Close:Q", title="Close", format=",.2f"))
        if "Volume" in chart_data:
            tooltip.insert(2, alt.Tooltip("Volume:Q", title="Volume", format=",.0f"))
        if "Average Price" in chart_data:
            tooltip.insert(3, alt.Tooltip("Average Price:Q", title="Average Price", format=",.2f"))
        if "USD Dollar Volume" in chart_data:
            tooltip.insert(4, alt.Tooltip("USD Dollar Volume:Q", title="USD Volume", format=",.0f"))
        symbol_labels = chart_data["Symbol"].dropna().astype(str).drop_duplicates().tolist()
        symbol_colors = label_color_map(symbol_labels)
        chart = (
            alt.Chart(chart_data)
            .mark_line(strokeWidth=2.4)
            .encode(
                x=alt.X("Date:T", title="Date"),
                y=alt.Y(
                    "Value:Q",
                    title=y_title,
                    scale=alt.Scale(zero=False),
                ),
                color=alt.Color(
                    "Symbol:N",
                    title=None,
                    legend=None,
                    scale=alt.Scale(
                        domain=list(symbol_colors.keys()),
                        range=list(symbol_colors.values()),
                    ),
                ),
                tooltip=tooltip,
            )
            .properties(height=460)
        )
    st.altair_chart(chart, width="stretch")
    if not chart_data.empty and "Symbol" in chart_data:
        symbol_labels = chart_data["Symbol"].dropna().astype(str).drop_duplicates().tolist()
        chart_legend([(label, label_color_map(symbol_labels)[label]) for label in symbol_labels])
    if mode == "Normalized":
        st.caption(
            "Each selected symbol starts at 100 on its first available close in the "
            "selected window, so the lines show relative growth rather than raw price."
        )
    elif mode in {"Volume", "Average Volume"}:
        st.caption("Volume is reported in traded units, not CAD market value.")
    elif mode == "Average USD Volume":
        st.caption(
            "Average USD volume uses a 20-day rolling average of estimated dollar "
            "volume: mean(open, high, low, close) x volume x latest FX rate to USD."
        )
    elif mode == "Rolling Volatility":
        st.caption("Rolling volatility is annualized from daily close-to-close returns.")


def highlighted_metric(label: str, value: str, detail: str | None = None) -> None:
    detail_markup = (
        f"""
            <span style="
                color: #92400e;
                font-size: 0.95rem;
                font-weight: 700;
                margin-left: 0.5rem;
                white-space: nowrap;
            ">({escape(detail)})</span>
        """
        if detail
        else ""
    )
    st.markdown(
        f"""
        <div style="
            display: inline-block;
            width: auto;
            max-width: 100%;
            border: 1px solid #f59e0b;
            border-left: 6px solid #f59e0b;
            background: #fffbeb;
            border-radius: 8px;
            padding: 0.75rem 1rem;
            min-height: 5.25rem;
            margin-bottom: 0.75rem;
        ">
            <div style="
                color: #92400e;
                font-size: 0.875rem;
                font-weight: 700;
                margin-bottom: 0.35rem;
            ">{escape(label)}</div>
            <div style="
                color: #7c2d12;
                font-size: 2rem;
                font-weight: 800;
                line-height: 1.1;
                overflow-wrap: anywhere;
            ">{escape(value)}{detail_markup}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_cash_yield_chart(yields: pd.DataFrame) -> None:
    chart_data = yield_chart_data(yields)
    if chart_data.empty:
        st.info("No CASH.TO yield history found yet.")
        return

    palette = chart_palette()
    chart = alt.layer(
        alt.Chart(chart_data)
        .mark_line(color=palette["actual"], strokeWidth=2.5, interpolate="step-after")
        .encode(
            x=alt.X("metric_date:T", title="Date"),
            y=alt.Y(
                "12-Month Trailing Yield:Q",
                title="Yield (%)",
                scale=alt.Scale(zero=False),
            ),
            tooltip=[
                alt.Tooltip("metric_date:T", title="Date"),
                alt.Tooltip(
                    "12-Month Trailing Yield:Q",
                    title="Derived 12-Month Distribution Yield",
                    format=".2f",
                ),
                alt.Tooltip("source:N", title="Source"),
            ],
        ),
    ).resolve_scale(y="shared").properties(height=380)

    st.subheader("CASH.TO Derived 12-Month Distribution Yield")
    st.altair_chart(chart, width="stretch")
    chart_legend([("Derived 12-Month Distribution Yield", palette["actual"])])


def render_cash_dividend_chart(transactions: pd.DataFrame) -> None:
    chart_data = cash_dividend_data(transactions)
    if chart_data.empty:
        return

    st.subheader("CASH.TO Distributions Received")
    chart = (
        alt.Chart(chart_data)
        .mark_bar(color=chart_palette()["target_growth"], opacity=0.82)
        .encode(
            x=alt.X("Payment Month:T", title="Payment month"),
            y=alt.Y("Amount:Q", title="Distribution received (CAD)"),
            tooltip=[
                alt.Tooltip("Payment Month:T", title="Payment month"),
                alt.Tooltip("Amount:Q", title="Distribution received", format=",.2f"),
            ],
        )
        .properties(height=320)
    )
    st.altair_chart(chart, width="stretch")


def render_account_allocation(accounts: pd.DataFrame) -> None:
    if accounts.empty:
        st.info("No account balance data is available yet.")
        return

    allocation = accounts.copy()
    allocation["current_balance"] = calc.calculate_account_allocation_table_allocation_current_balance(allocation)
    allocation = calc.select_account_allocation_table_allocation(allocation)
    if allocation.empty:
        st.info("No positive account balances found.")
        return

    total_balance = calc.calculate_account_allocation_table_total_balance(allocation)
    if total_balance <= 0:
        st.info("No positive account balances found.")
        return

    allocation["account_type_label"] = allocation["account_type"].apply(account_type_label)
    allocation["allocation_pct"] = calc.calculate_account_allocation_table_allocation_allocation_pct(allocation, total_balance)
    allocation["allocation_pct_display"] = calc.calculate_account_allocation_table_allocation_allocation_pct_display(allocation)
    allocation["account_label"] = allocation.apply(
        lambda row: (
            str(row["account_name"]).strip()
            if not row.get("institution")
            else f"{str(row['account_name']).strip()} ({str(row['institution']).strip()})"
        ),
        axis=1,
    )
    allocation = allocation.sort_values("current_balance", ascending=False).reset_index(
        drop=True
    )

    account_labels = allocation["account_label"].dropna().astype(str).tolist()
    account_colors = label_color_map(account_labels)
    chart = (
        alt.Chart(allocation)
        .mark_arc(innerRadius=58, outerRadius=130)
        .encode(
            theta=alt.Theta("current_balance:Q", stack=True),
            color=alt.Color(
                "account_label:N",
                title="Account",
                legend=None,
                scale=alt.Scale(
                    domain=list(account_colors.keys()),
                    range=list(account_colors.values()),
                ),
            ),
            tooltip=[
                alt.Tooltip("account_name:N", title="Account"),
                alt.Tooltip("institution:N", title="Institution"),
                alt.Tooltip("account_type_label:N", title="Account type"),
                alt.Tooltip("current_balance:Q", title="Balance", format=",.2f"),
                alt.Tooltip("allocation_pct:Q", title="Allocation", format=".2%"),
                alt.Tooltip("cash_balance:Q", title="Cash balance", format=",.2f"),
                alt.Tooltip(
                    "holdings_market_value:Q",
                    title="Holdings value",
                    format=",.2f",
                ),
            ],
        )
        .properties(height=380)
    )
    st.altair_chart(chart, width="stretch")
    chart_legend([(label, account_colors[label]) for label in account_labels])
    st.caption(f"Total account balance: {total_balance:,.2f}")
    st.dataframe(
        allocation,
        width="stretch",
        hide_index=True,
        column_config={
            "account_name": "Account",
            "institution": "Institution",
            "account_type_label": "Account type",
            "current_balance": st.column_config.NumberColumn("Balance", format="%.2f"),
            "allocation_pct_display": st.column_config.NumberColumn(
                "Allocation",
                format="%.2f%%",
            ),
            "cash_balance": st.column_config.NumberColumn(
                "Cash",
                format="%.2f",
            ),
            "holdings_market_value": st.column_config.NumberColumn(
                "Holdings",
                format="%.2f",
            ),
        },
        column_order=[
            "account_name",
            "institution",
            "account_type_label",
            "current_balance",
            "allocation_pct_display",
            "cash_balance",
            "holdings_market_value",
        ],
    )


def render_account_balance_chart(accounts: pd.DataFrame) -> None:
    if accounts.empty:
        st.info("No account balance data is available yet.")
        return

    chart_data = accounts.copy()
    chart_data["current_balance"] = calc.calculate_account_balance_chart_chart_data_current_balance(chart_data)
    chart_data = calc.select_account_balance_chart_chart_data(chart_data)
    if chart_data.empty:
        st.info("No non-zero account balances found.")
        return

    chart_data["account_type_label"] = chart_data["account_type"].apply(account_type_label)
    chart_data["account_label"] = chart_data.apply(
        lambda row: (
            str(row["account_name"]).strip()
            if not row.get("institution")
            else f"{str(row['account_name']).strip()} ({str(row['institution']).strip()})"
        ),
        axis=1,
    )
    chart_data["balance_label"] = chart_data["current_balance"].map(lambda value: f"{value:,.2f}")
    chart_data = chart_data.sort_values("current_balance", ascending=False).reset_index(
        drop=True
    )

    text_align = "left" if (chart_data["current_balance"] >= 0).all() else "center"
    text_dx = 6 if (chart_data["current_balance"] >= 0).all() else 0
    chart = alt.layer(
        alt.Chart(chart_data)
        .mark_bar(color=chart_palette()["actual"], cornerRadiusEnd=4, opacity=0.88)
        .encode(
            x=alt.X("current_balance:Q", title="Balance"),
            y=alt.Y(
                "account_label:N",
                title=None,
                sort=chart_data["account_label"].tolist(),
            ),
            tooltip=[
                alt.Tooltip("account_name:N", title="Account"),
                alt.Tooltip("institution:N", title="Institution"),
                alt.Tooltip("account_type_label:N", title="Account type"),
                alt.Tooltip("current_balance:Q", title="Balance", format=",.2f"),
                alt.Tooltip("cash_balance:Q", title="Cash balance", format=",.2f"),
                alt.Tooltip(
                    "holdings_market_value:Q",
                    title="Holdings value",
                    format=",.2f",
                ),
            ],
        ),
        alt.Chart(chart_data)
        .mark_text(
            align=text_align,
            baseline="middle",
            dx=text_dx,
            color="#f9fafb" if is_dark_theme() else "#111827",
            fontWeight="bold",
        )
        .encode(
            x=alt.X("current_balance:Q"),
            y=alt.Y("account_label:N", sort=chart_data["account_label"].tolist()),
            text="balance_label:N",
        ),
    ).properties(height=calc.allocation_chart_height(chart_data))
    st.altair_chart(chart, width="stretch")


def render_labeled_donut_chart(
    *,
    values: pd.DataFrame,
    category_field: str,
    value_field: str,
    label_text: str,
    color_range: list[str],
    tooltip: list[Any],
    height: int = 250,
) -> None:
    text_color = "#f9fafb" if is_dark_theme() else "#111827"
    chart = (
        alt.Chart(values)
        .mark_arc(innerRadius=60, outerRadius=96)
        .encode(
            theta=alt.Theta(f"{value_field}:Q", stack=True),
            color=alt.Color(
                f"{category_field}:N",
                scale=alt.Scale(
                    domain=values[category_field].tolist(),
                    range=color_range,
                ),
                legend=None,
            ),
            tooltip=tooltip,
        )
    )
    label = (
        alt.Chart(pd.DataFrame([{"label": label_text}]))
        .mark_text(
            size=19,
            fontWeight="bold",
            align="center",
            baseline="middle",
            color=text_color,
        )
        .encode(text="label:N")
    )
    st.altair_chart((chart + label).properties(height=height), width="stretch")


def render_global_portfolio_overview(portfolio_schema: str) -> None:
    try:
        portfolios = load_portfolios(portfolio_schema)
        allocation_plans = load_asset_allocation_plans(portfolio_schema)
        holding_values = load_holding_current_values(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    overview = build_global_portfolio_overview(portfolios, holding_values)
    overview = calc.add_portfolio_overview_targets(overview, allocation_plans)
    if overview.empty:
        st.info("No active portfolios are available yet.")
        return

    donut_colors = ["#60a5fa", "#22c55e", "#f59e0b", "#f87171",
                    "#a78bfa", "#2dd4bf", "#fb7185", "#c084fc"]
    color_by_name = dict(zip(overview["name"], cycle(donut_colors)))
    for title, value_field, share_field in [
        ("Target Value Allocation", "target_value", "target_allocation_pct"),
        ("Actual Value Allocation", "market_value", "allocation_pct"),
    ]:
        st.subheader(title)
        portfolio_allocation = calc.portfolio_overview_allocation_rows(overview, value_field)
        if portfolio_allocation.empty:
            st.info("No target values set yet." if value_field == "target_value" else "No portfolio market values are available yet.")
            continue
        total_value = portfolio_allocation["chart_total"].iloc[0]
        colors = [color_by_name[name] for name in portfolio_allocation["name"]]
        render_labeled_donut_chart(
            values=portfolio_allocation,
            category_field="name",
            value_field=value_field,
            label_text=f"{total_value:,.0f}",
            color_range=colors,
            tooltip=[
                alt.Tooltip("name:N", title="Portfolio"),
                alt.Tooltip(f"{value_field}:Q", title="Value", format=",.2f"),
                alt.Tooltip(f"{share_field}:Q", title="Allocation", format=".2%"),
            ],
            height=300,
        )
        chart_legend(list(zip(portfolio_allocation["name"].tolist(), colors)))
        st.caption(f"Total value: {total_value:,.2f}")

    st.dataframe(
        overview[
            [
                "name",
                "target_value",
                "market_value",
                "allocation_pct_display",
                "horizon_range_label",
                "horizon_midpoint_years",
            ]
        ],
        width="stretch",
        hide_index=True,
        column_config={
            "name": "Portfolio",
            "target_value": st.column_config.NumberColumn("Target Value", format="%.2f"),
            "market_value": st.column_config.NumberColumn("Market Value", format="%.2f"),
            "allocation_pct_display": st.column_config.NumberColumn(
                "Allocation",
                format="%.2f%%",
            ),
            "horizon_range_label": "Time Horizon",
            "horizon_midpoint_years": st.column_config.NumberColumn(
                "Midpoint (Years)",
                format="%.1f",
            ),
        },
        column_order=[
            "name",
            "target_value",
            "market_value",
            "allocation_pct_display",
            "horizon_range_label",
            "horizon_midpoint_years",
        ],
    )

    st.subheader("Time Horizon Allocation")
    horizon_order = ["Short term", "Medium term", "Long term", "Unspecified"]
    horizon_labels = {
        "Short term": "Short term (<= 3y)",
        "Medium term": "Medium term (3-10y)",
        "Long term": "Long term (> 10y)",
        "Unspecified": "Unspecified",
    }
    horizon_overview = overview.copy()
    horizon_overview["bucket_label"] = horizon_overview["horizon_bucket"].map(horizon_labels)
    bucket_totals = (
        calc.calculate_global_portfolio_overview_bucket_totals(horizon_overview)
    )
    bucket_totals["bucket_order"] = bucket_totals["horizon_bucket"].map(
        {bucket: index for index, bucket in enumerate(horizon_order)}
    )
    bucket_totals = bucket_totals.sort_values("bucket_order").reset_index(drop=True)
    bucket_totals["value_label"] = bucket_totals["market_value"].map(lambda value: f"{value:,.2f}")

    if calc.has_no_positive_horizon_values(bucket_totals):
        st.info("No time horizon allocation data is available yet.")
    else:
        palette = {
            "Short term (<= 3y)": "#60a5fa",
            "Medium term (3-10y)": "#f59e0b",
            "Long term (> 10y)": "#22c55e",
            "Unspecified": "#94a3b8",
        }
        chart = alt.layer(
            alt.Chart(bucket_totals)
            .mark_bar(cornerRadiusEnd=6)
            .encode(
                y=alt.Y(
                    "bucket_label:N",
                    title="Time horizon bucket",
                    sort=bucket_totals["bucket_label"].tolist(),
                ),
                x=alt.X("market_value:Q", title="Market value"),
                color=alt.Color(
                    "bucket_label:N",
                    scale=alt.Scale(
                        domain=list(palette.keys()),
                        range=list(palette.values()),
                    ),
                    legend=None,
                ),
                tooltip=[
                    alt.Tooltip("bucket_label:N", title="Bucket"),
                    alt.Tooltip("market_value:Q", title="Market value", format=",.2f"),
                    alt.Tooltip("portfolio_count:Q", title="Portfolios"),
                ],
            ),
            alt.Chart(bucket_totals)
            .mark_text(
                dx=8,
                align="left",
                baseline="middle",
                fontWeight="bold",
                color="#f9fafb" if is_dark_theme() else "#111827",
            )
            .encode(
                y=alt.Y("bucket_label:N", sort=bucket_totals["bucket_label"].tolist()),
                x=alt.X("market_value:Q"),
                text="value_label:N",
            ),
        ).properties(height=320)
        st.altair_chart(chart, width="stretch")
        chart_legend(list(palette.items()))

    st.caption(
        "Time horizon buckets use each portfolio's horizon midpoint: (min years + max years) / 2."
    )
    st.dataframe(
        overview[
            [
                "name",
                "horizon_range_label",
                "horizon_midpoint_years",
                "horizon_bucket",
                "market_value",
            ]
        ],
        width="stretch",
        hide_index=True,
        column_config={
            "name": "Portfolio",
            "horizon_range_label": "Time Horizon",
            "horizon_midpoint_years": st.column_config.NumberColumn(
                "Midpoint (Years)",
                format="%.1f",
            ),
            "horizon_bucket": "Bucket",
            "market_value": st.column_config.NumberColumn("Market Value", format="%.2f"),
        },
        column_order=[
            "name",
            "horizon_range_label",
            "horizon_midpoint_years",
            "horizon_bucket",
            "market_value",
        ],
    )


def render_tax_advantaged_coverage(accounts: pd.DataFrame) -> None:
    if accounts.empty:
        st.info("No account balance data is available yet.")
        return

    balances = accounts.copy()
    balances["current_balance"] = calc.calculate_tax_advantaged_coverage_balances_current_balance(balances)
    total_balance = calc.calculate_tax_advantaged_coverage_total_balance(balances)
    if total_balance <= 0:
        st.info("No positive account balances found.")
        return

    protected_balance = calc.calculate_tax_advantaged_coverage_protected_balance(balances)
    unprotected_balance = calc.calculate_tax_advantaged_coverage_unprotected_balance(protected_balance, total_balance)
    coverage_pct = calc.calculate_tax_advantaged_coverage_coverage_pct(protected_balance, total_balance)
    chart_data = pd.DataFrame(
        [
            {"segment": "Protected", "value": protected_balance},
            {"segment": "Unprotected", "value": unprotected_balance},
        ]
    )
    palette = chart_palette()
    render_labeled_donut_chart(
        values=chart_data,
        category_field="segment",
        value_field="value",
        label_text=f"{coverage_pct:.0%}",
        color_range=[palette["target_growth"], "rgba(148, 163, 184, 0.28)"],
        tooltip=[
            alt.Tooltip("segment:N", title="Segment"),
            alt.Tooltip("value:Q", title="Balance", format=",.2f"),
        ],
        height=260,
    )
    col1, col2, col3 = st.columns(3)
    col1.metric("Protected balance", format_optional_number(protected_balance))
    col2.metric("Total account balance", format_optional_number(total_balance))
    col3.metric("Coverage", f"{coverage_pct:.2%}")

    by_wrapper = (
        calc.calculate_tax_advantaged_coverage_by_wrapper(balances)
    )
    if not by_wrapper.empty:
        by_wrapper["wrapper_label"] = by_wrapper["account_type"].apply(account_type_label)
        st.dataframe(
            by_wrapper,
            width="stretch",
            hide_index=True,
            column_config={
                "wrapper_label": "Registered account",
                "current_balance": st.column_config.NumberColumn(
                    "Protected balance",
                    format="%.2f",
                ),
            },
            column_order=["wrapper_label", "current_balance"],
        )


def render_return_vs_inflation_page(price_schema: str, portfolio_schema: str) -> None:
    try:
        inflation = load_canada_inflation(price_schema)
        current_holdings = calc.holdings_included_in_total_assets(
            load_holding_current_values(portfolio_schema), load_portfolios(portfolio_schema)
        )
    except RuntimeError as error:
        st.error(str(error))
        return

    st.metric("Current weighted expected return rate", calc.format_optional_percent_value(
        calc.current_expected_return_rate(current_holdings)
    ))
    st.caption("Expected annual rate from current active holdings; this is not realized investment performance.")

    st.subheader("Canada Inflation")
    st.caption(
        "The chart itself is not implemented yet. Public mode stays read-only and displays the saved Canada inflation rows that will feed the future return-vs-inflation view."
    )

    latest_row = inflation.iloc[0] if not inflation.empty else None
    metric_cols = st.columns(3)
    metric_cols[0].metric(
        "Latest inflation rate",
        (
            f"{float(latest_row['inflation_rate']):.2f}%"
            if latest_row is not None and pd.notna(latest_row.get("inflation_rate"))
            else "Not set"
        ),
    )
    metric_cols[1].metric(
        "Latest observation month",
        (
            pd.to_datetime(latest_row["observation_month"]).strftime("%Y-%m")
            if latest_row is not None and pd.notna(latest_row.get("observation_month"))
            else "Not set"
        ),
    )
    metric_cols[2].metric("Rows stored", f"{calc.item_count(inflation):,}")

    if inflation.empty:
        st.info("No Canada inflation rows have been entered yet.")
        return

    st.info("Return-vs-inflation chart is not implemented yet. The inflation data layer is ready.")
    display = inflation.copy()
    display["observation_month_label"] = display["observation_month"].dt.strftime("%Y-%m")
    st.dataframe(
        display,
        width="stretch",
        hide_index=True,
        column_config={
            "observation_month_label": "Observation Month",
            "inflation_rate": st.column_config.NumberColumn(
                "Inflation Rate",
                format="%.2f%%",
            ),
            "source": "Source",
            "notes": "Notes",
            "updated_at": st.column_config.DatetimeColumn("Updated At"),
        },
        column_order=[
            "observation_month_label",
            "inflation_rate",
            "source",
            "notes",
            "updated_at",
        ],
    )


def render_registered_room_card(status_row: pd.Series) -> None:
    wrapper_label = account_type_label(status_row.get("wrapper_type"))
    total_room_raw = calc.calculate_registered_room_card_total_room_raw(status_row)
    used_room_raw = calc.calculate_registered_room_card_used_room_raw(status_row)
    total_room = 0.0 if pd.isna(total_room_raw) else float(total_room_raw)
    used_room = 0.0 if pd.isna(used_room_raw) else float(used_room_raw)
    remaining_room = float(status_row.get("remaining_room", 0) or 0)
    overused_room = float(status_row.get("overused_room", 0) or 0)
    chart_used = calc.calculate_registered_room_card_chart_used(used_room)
    chart_remaining = calc.calculate_registered_room_card_chart_remaining(remaining_room)
    palette = chart_palette()

    st.subheader(f"{wrapper_label} Room")
    if total_room > 0:
        render_labeled_donut_chart(
            values=pd.DataFrame(
                [
                    {"segment": "Used", "value": chart_used},
                    {"segment": "Remaining", "value": chart_remaining},
                ]
            ),
            category_field="segment",
            value_field="value",
            label_text=("Not available" if pd.isna(status_row.get("used_pct"))
                        else f"{float(status_row.get('used_pct')):.0%}"),
            color_range=[palette["actual"], "rgba(148, 163, 184, 0.28)"],
            tooltip=[
                alt.Tooltip("segment:N", title="Segment"),
                alt.Tooltip("value:Q", title="Room", format=",.2f"),
            ],
            height=240,
        )
    else:
        st.info("No total room value has been set yet.")

    col1, col2 = st.columns(2)
    col1.metric("Used room", format_optional_number(used_room))
    col2.metric("Remaining room", format_optional_number(remaining_room))
    col3, col4 = st.columns(2)
    col3.metric("Total room", format_optional_number(total_room))
    col4.metric("Protected balance", format_optional_number(status_row.get("protected_balance")))
    if overused_room > 0:
        st.warning(f"{wrapper_label} is over room by {overused_room:,.2f}.")
    notes = status_row.get("notes")
    if notes is not None and not pd.isna(notes) and str(notes).strip():
        st.caption(str(notes).strip())


def render_tax_benefit_details(
    accounts: pd.DataFrame,
    room_status: pd.DataFrame,
) -> None:
    audit = room_status.attrs.get("room_audit", pd.DataFrame())
    if not audit.empty:
        if audit["warning"].ne("").any():
            st.warning("Some transactions need review. Check the calculation audit before relying on remaining room.")
        with st.expander("Contribution room calculation audit"):
            st.dataframe(audit.astype({"used_room_delta": float}), use_container_width=True)
            st.download_button("Download calculation audit", audit.to_csv(index=False),
                               "registered_room_audit.csv", "text/csv")
            st.dataframe(room_status[["wrapper_type", "database_used_room", "used_room"]],
                         use_container_width=True)

    st.subheader("Tax Advantaged Coverage")
    render_tax_advantaged_coverage(accounts)

    status_by_wrapper = {
        str(row["wrapper_type"]): row for _, row in room_status.iterrows()
    } if not room_status.empty else {}

    wrapper_cols = st.columns(calc.item_count(REGISTERED_ACCOUNT_TYPES))
    for column, wrapper_type in zip(wrapper_cols, REGISTERED_ACCOUNT_TYPES):
        with column:
            row = status_by_wrapper.get(wrapper_type)
            if row is None:
                row = pd.Series(
                    {
                        "wrapper_type": wrapper_type,
                        "total_room": 0,
                        "used_room": 0,
                        "remaining_room": 0,
                        "protected_balance": 0,
                    }
                )
            render_registered_room_card(row)


def render_holdings_principal_vs_growth(
    holding_values: pd.DataFrame,
    transactions: pd.DataFrame | None = None,
) -> None:
    overview = active_holdings_overview_rows(holding_values, transactions)
    if overview.empty:
        st.info("No active holdings found for principal vs growth.")
        return

    palette = chart_palette()

    view_mode = st.radio(
        "View Mode",
        ["View by Portfolio", "View by Asset Type"],
        horizontal=True,
        key="holdings_principal_growth_view_mode",
    )

    overview["portfolio_filter_label"] = overview["portfolio_name"].fillna(
        "Unknown portfolio"
    ).astype(str)
    overview["asset_type_filter_label"] = overview["asset_type"].apply(asset_type_label)
    overview["display_name"] = overview.apply(holdings_display_name, axis=1)

    filter_col, _ = st.columns([1, 2.2])
    if view_mode == "View by Portfolio":
        portfolio_filter_options = list(
            dict.fromkeys(overview["portfolio_filter_label"].tolist())
        )
        selected_portfolio = filter_col.selectbox(
            "Filter",
            portfolio_filter_options,
            key="holdings_principal_growth_portfolio",
        )
        overview = calc.select_holdings_principal_vs_growth_overview(overview, selected_portfolio)
    else:
        selected_asset_type = filter_col.selectbox(
            "Filter",
            sorted(overview["asset_type_filter_label"].unique().tolist()),
            key="holdings_principal_growth_asset_type",
        )
        overview = calc.select_holdings_principal_vs_growth_overview_2(overview, selected_asset_type)

    if overview.empty:
        st.info("No holdings matched the selected filter.")
        return

    overview["holding_axis_label"] = overview.apply(
        lambda row: principal_growth_axis_name(row, view_mode),
        axis=1,
    )

    chart_rows = calc.calculate_holdings_principal_vs_growth_chart_rows(overview)
    chart_rows = calc.select_holdings_principal_vs_growth_chart_rows(chart_rows)
    if chart_rows.empty:
        st.info("No principal or growth values found for active holdings.")
        return

    label_threshold = calc.calculate_holdings_principal_vs_growth_label_threshold(overview)
    principal_inside_rows: list[dict[str, Any]] = []
    principal_outside_rows: list[dict[str, Any]] = []
    growth_inside_rows: list[dict[str, Any]] = []
    growth_outside_rows: list[dict[str, Any]] = []
    for _, row in overview.iterrows():
        axis_label = row["holding_axis_label"]
        principal_value = float(row["principal_value"])
        growth_value = float(row["growth_value"])

        if principal_value != 0:
            principal_inside = calc.calculate_holdings_principal_vs_growth_principal_inside(label_threshold, principal_value)
            target_rows = principal_inside_rows if principal_inside else principal_outside_rows
            target_rows.append(
                calc.principal_bar_label(axis_label, principal_inside, principal_value)
            )

        if calc.has_visible_growth(growth_value):
            if growth_value > 0:
                growth_inside = calc.calculate_holdings_principal_vs_growth_growth_inside(growth_value, label_threshold)
                growth_end = calc.calculate_holdings_principal_vs_growth_growth_end(growth_value, principal_value)
                (growth_inside_rows if growth_inside else growth_outside_rows).append(
                    calc.positive_growth_bar_label(axis_label, growth_end, growth_inside, growth_value, principal_value)
                )
            else:
                growth_inside = calc.calculate_holdings_principal_vs_growth_growth_inside(growth_value, label_threshold)
                (growth_inside_rows if growth_inside else growth_outside_rows).append(
                    calc.negative_growth_bar_label(axis_label, growth_inside, growth_value)
                )

    bar_chart = (
        alt.Chart(chart_rows)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            y=alt.Y(
                "holding_axis_label:N",
                title="Holding",
                sort=overview["holding_axis_label"].tolist(),
            ),
            x=alt.X("value:Q", title="Amount"),
            color=alt.Color(
                "component:N",
                scale=alt.Scale(
                    domain=["Principal Value", "Growth Value"],
                    range=[palette["actual"], palette["target_growth"]],
                ),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("holding_axis_label:N", title="Name"),
                alt.Tooltip("portfolio_name:N", title="Portfolio"),
                alt.Tooltip("asset_type_label:N", title="Asset type"),
                alt.Tooltip("holding_label:N", title="Holding detail"),
                alt.Tooltip("component:N", title="Component"),
                alt.Tooltip("value:Q", title="Amount", format=",.2f"),
            ],
        )
    )
    label_layers: list[Any] = []
    if principal_inside_rows:
        label_layers.append(
            alt.Chart(pd.DataFrame(principal_inside_rows))
            .mark_text(fontSize=11, fontWeight="bold", color="#f9fafb", align="center")
            .encode(
                y=alt.Y("holding_axis_label:N", sort=overview["holding_axis_label"].tolist()),
                x=alt.X("x:Q"),
                text="text:N",
            )
        )
    if principal_outside_rows:
        label_layers.append(
            alt.Chart(pd.DataFrame(principal_outside_rows))
            .mark_text(fontSize=11, fontWeight="bold", color="#f9fafb", align="left", dx=8)
            .encode(
                y=alt.Y("holding_axis_label:N", sort=overview["holding_axis_label"].tolist()),
                x=alt.X("x:Q"),
                text="text:N",
            )
        )
    if growth_inside_rows:
        label_layers.append(
            alt.Chart(pd.DataFrame(growth_inside_rows))
            .mark_text(fontSize=11, fontWeight="bold", color="#f9fafb", align="center")
            .encode(
                y=alt.Y("holding_axis_label:N", sort=overview["holding_axis_label"].tolist()),
                x=alt.X("x:Q"),
                text="text:N",
            )
        )
    if growth_outside_rows:
        outside_growth = pd.DataFrame(growth_outside_rows)
        positive_growth = outside_growth[~outside_growth["is_negative"]]
        negative_growth = outside_growth[outside_growth["is_negative"]]
        if not positive_growth.empty:
            label_layers.append(
                alt.Chart(positive_growth)
                .mark_text(
                    fontSize=11,
                    fontWeight="bold",
                    color=palette["target_growth"],
                    align="left",
                    dx=8,
                )
                .encode(
                    y=alt.Y("holding_axis_label:N", sort=overview["holding_axis_label"].tolist()),
                    x=alt.X("x:Q"),
                    text="text:N",
                )
            )
        if not negative_growth.empty:
            label_layers.append(
                alt.Chart(negative_growth)
                .mark_text(
                    fontSize=11,
                    fontWeight="bold",
                    color=palette["target_growth"],
                    align="right",
                    dx=-8,
                )
                .encode(
                    y=alt.Y("holding_axis_label:N", sort=overview["holding_axis_label"].tolist()),
                    x=alt.X("x:Q"),
                    text="text:N",
                )
            )
    chart = bar_chart
    for layer in label_layers:
        chart = chart + layer
    st.altair_chart(
        chart.properties(height=calc.holdings_growth_chart_height(overview)),
        width="stretch",
    )
    chart_legend(
        [
            ("Principal Value", palette["actual"]),
            ("Growth Value", palette["target_growth"]),
        ]
    )


def render_holdings_expected_return_rate(holding_values: pd.DataFrame) -> None:
    overview = active_holdings_overview_rows(holding_values)
    if overview.empty:
        st.info("No active holdings found for expected return rate.")
        return

    comparison = overview[["holding_label", "expected_return_rate"]].copy()
    comparison = comparison.dropna(subset=["expected_return_rate"])
    if comparison.empty:
        st.info("No expected return rates have been set for active holdings.")
        return

    comparison = comparison.sort_values(
        "expected_return_rate",
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    st.dataframe(
        comparison,
        width="stretch",
        hide_index=True,
        column_config={
            "holding_label": "Holding",
            "expected_return_rate": st.column_config.NumberColumn(
                "Expected Return Rate",
                format="%.2f%%",
            ),
        },
        column_order=["holding_label", "expected_return_rate"],
    )


def render_portfolio_triangles_overview(portfolio_schema: str) -> None:
    try:
        portfolios = load_portfolios(portfolio_schema)
        holdings = load_holding_current_values(portfolio_schema)
        targets = load_portfolio_preference_targets(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    if portfolios.empty:
        st.info("No portfolios available for planning yet.")
        return
    st.caption("Compare current scores and saved targets for each portfolio, including plans that are not funded yet.")
    cards = calc.portfolio_triangle_comparison_data(portfolios, holdings, targets)
    columns = cycle(st.columns(2))
    for card in cards:
        with next(columns):
            with st.container(border=True):
                st.subheader(card["name"])
                components.html(
                    calc.svg_triangle_radar(card["current_scores"], card["target_scores"]),
                    height=430,
                    scrolling=False,
                )
                if not card["has_holdings"]:
                    st.info("No funded holdings yet. Showing saved targets for planning.")
                elif card["current_scores"].empty:
                    st.info("Holdings are not scored yet. Showing saved targets for planning.")
                if card["target_scores"].empty:
                    st.caption("Targets not set. Configure Portfolio Planning > Portfolio Preference Targets.")


def render_global_investment_triangle(portfolio_schema: str) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    active_holdings = active_detail_rows(holding_values)
    if active_holdings.empty:
        st.info("No active holdings found for investment triangle.")
        return

    active_holdings = add_allocation_value(active_holdings)
    active_holdings = calc.select_global_investment_triangle_active_holdings(active_holdings)
    if active_holdings.empty:
        st.info("No positive holding allocation values found across portfolios.")
        return

    score_columns = ["risk_score", "liquidity_score", "return_score"]
    for column in [*score_columns, "allocation_value", "current_value"]:
        if column not in active_holdings:
            active_holdings[column] = pd.NA
        active_holdings[column] = calc.calculate_global_investment_triangle_active_holdings(active_holdings, column)

    weighted_scores = investment_triangle_weighted_scores(active_holdings)
    total_value = calc.calculate_global_investment_triangle_total_value(active_holdings)
    scored_value = calc.calculate_global_investment_triangle_scored_value(active_holdings, score_columns)

    metric_cols = st.columns(4)
    metric_cols[0].metric("Current total value", f"{total_value:,.2f}")
    metric_cols[1].metric(
        "Weighted risk",
        calc.select_portfolio_investment_triangle_value(weighted_scores),
    )
    metric_cols[2].metric(
        "Weighted liquidity",
        calc.select_portfolio_investment_triangle_value_2(weighted_scores),
    )
    metric_cols[3].metric(
        "Weighted return",
        calc.select_portfolio_investment_triangle_value_3(weighted_scores),
    )

    components.html(svg_triangle_radar(weighted_scores), height=430, scrolling=False)
    st.caption(
        "Scores are weighted by current holding value across all active holdings. Missing scores are excluded from that dimension's weighted average."
    )
    st.caption(
        f"Scored current value coverage: {scored_value:,.2f} of {total_value:,.2f} current value."
    )

    distribution_specs = [
        ("return_score", "Return"),
        ("liquidity_score", "Liquidity"),
        ("risk_score", "Risk"),
    ]
    for score_column, label in distribution_specs:
        st.subheader(f"{label} Allocation")
        distribution = investment_triangle_distribution(
            active_holdings,
            score_column,
            label,
        )
        chart = (
            alt.Chart(distribution)
            .mark_bar()
            .encode(
                x=alt.X("bucket:O", title=f"{label} score bucket"),
                y=alt.Y("allocation_value:Q", title="Current value"),
                tooltip=[
                    alt.Tooltip("bucket:O", title="Score bucket"),
                    alt.Tooltip("allocation_value:Q", title="Current value", format=",.2f"),
                ],
            )
            .properties(height=260)
        )
        st.altair_chart(chart, width="stretch")

        detail_rows = active_holdings[active_holdings[score_column].notna()].copy()
        if detail_rows.empty:
            st.info(f"No holdings have a {label.lower()} score yet.")
            continue

        detail_rows["bucket"] = calc.calculate_global_investment_triangle_detail_rows_bucket(detail_rows, score_column)
        detail_rows["holding_label"] = calc.calculate_global_investment_triangle_detail_rows_holding_label(detail_rows)
        st.dataframe(
            detail_rows[
                [
                    "holding_label",
                    "asset_type",
                    score_column,
                    "bucket",
                    "allocation_value",
                ]
            ].sort_values(["bucket", "allocation_value"], ascending=[False, False]),
            width="stretch",
            hide_index=True,
            column_config={
                "holding_label": "Holding",
                "asset_type": "Asset type",
                score_column: st.column_config.NumberColumn(
                    f"{label} score",
                    format="%.1f",
                ),
                "bucket": st.column_config.NumberColumn("Score bucket", format="%d"),
                "allocation_value": st.column_config.NumberColumn(
                    "Current value",
                    format="%.2f",
                ),
            },
        )


def render_cash_page(
    price_schema: str,
    portfolio_schema: str,
    lookback_days: int | None,
    show_rows: bool,
) -> None:
    start_date = (
        calc.calculate_cash_page_start_date(lookback_days)
    )

    try:
        transactions = load_transactions(portfolio_schema, "CASH.TO")
    except RuntimeError:
        transactions = pd.DataFrame()

    try:
        prices = load_prices(price_schema, "CASH.TO", start_date)
        yields = load_fund_yields(price_schema, "CASH.TO", start_date)
        distributions = load_fund_distributions(price_schema, "CASH.TO")
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    summary = cash_position_summary(transactions, prices)
    latest_yield = latest_metric_row(yields)
    expected_ex_date, expected_payment_date = expected_distribution_dates(distributions)

    st.subheader("CASH.TO - Global X High Interest Savings ETF")
    highlighted_metric(
        "Annualized distribution yield",
        metric_percent_label(latest_yield, "annualized_distribution_yield"),
        f"Updated {metric_date_label(latest_yield)}",
    )

    col1, col2, col3, col4 = st.columns(4)
    col1.metric(
        "Principal value",
        f"{summary['principal']:,.2f}" if summary["principal"] is not None else "Not set",
    )
    col2.metric(
        "Distributions received",
        f"{summary['dividends']:,.2f}" if summary["dividends"] is not None else "Not set",
    )
    col3.metric(
        "Total value + dividends",
        f"{summary['total_value']:,.2f}" if summary["total_value"] is not None else "Not set",
        (
            f"Market value {summary['market_value']:,.2f}"
            if summary["market_value"] is not None
            else None
        ),
    )
    col4.metric(
        "Total gain",
        f"{summary['total_gain']:,.2f}" if summary["total_gain"] is not None else "Not set",
        f"{summary['gain_rate']:.2%}" if summary["gain_rate"] is not None else None,
    )

    col5, col6, col7, col8 = st.columns(4)
    col5.metric(
        "Gross yield",
        metric_percent_label(latest_yield, "gross_yield"),
    )
    col6.metric(
        "12-month trailing yield",
        metric_percent_label(latest_yield, "twelve_month_trailing_yield"),
    )
    col7.metric("Expected ex-dividend date", expected_ex_date)
    col8.metric("Expected payment date", expected_payment_date)

    st.caption(
        "Annualized distribution yield and gross yield are current official "
        "Global X metrics. The historical chart uses 12-month trailing yield, "
        "with older rows derived from distributions and market closes."
    )

    render_total_gain_rate_donut(summary["gain_rate"])
    render_cash_yield_chart(yields)
    render_average_volume_chart("CASH.TO", prices)
    render_cash_dividend_chart(transactions)

    if transactions.empty:
        st.info("No transaction history found for CASH.TO.")
    else:
        st.subheader("Transaction History")
        st.dataframe(transactions, width="stretch", hide_index=True)

    if show_rows:
        st.subheader("Yield Rows")
        st.dataframe(yields, width="stretch", hide_index=True)
        st.subheader("Distribution Rows")
        st.dataframe(distributions, width="stretch", hide_index=True)


def render_asset_page(
    price_schema: str,
    portfolio_schema: str,
    assets: pd.DataFrame,
    lookback_days: int | None,
    target_cagr: float,
    show_rows: bool,
    symbol: str,
) -> None:
    matching_assets = calc.select_asset_page_matching_assets(assets, symbol)
    if matching_assets.empty:
        st.warning(f"{symbol} is not registered in Supabase assets.")
        st.stop()

    selected_asset = matching_assets.iloc[0].to_dict()
    display_start_date = (
        calc.calculate_research_comparison_page_start_date(lookback_days)
    )
    start_date = calc.calculate_asset_page_start_date(EMA_HISTORY_DAYS, display_start_date)

    try:
        prices = load_prices(price_schema, symbol, start_date)
        holdings = load_holdings(portfolio_schema, symbol)
        transactions = load_transactions(portfolio_schema, symbol)
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    if prices.empty:
        st.warning(f"No price rows found for {symbol}.")
        st.stop()

    display_prices = (
        calc.select_asset_page_display_prices(display_start_date, lookback_days, prices)
    )
    if display_prices.empty:
        display_prices = prices

    average_cost, total_quantity = holding_summary(holdings)

    latest = prices.iloc[-1]
    latest_close = float(latest["close"])
    latest_date = latest["price_date"].date().isoformat()
    gain_per_unit = calc.calculate_asset_page_gain_per_unit(average_cost, latest_close)
    gain_pct = calc.calculate_asset_page_gain_pct(average_cost, gain_per_unit)
    principal_value = (
        calc.calculate_asset_page_principal_value(average_cost, total_quantity)
    )
    market_value = calc.calculate_asset_page_market_value(latest_close, total_quantity)
    total_gain = (
        calc.calculate_asset_page_total_gain(gain_per_unit, total_quantity)
    )
    total_return_pct = calc.calculate_asset_page_total_return_pct(principal_value, total_gain)

    st.subheader(f"{symbol} - {selected_asset.get('name', symbol)}")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Latest close", f"{latest_close:,.2f}", latest_date)
    col2.metric(
        "Weighted average cost",
        f"{average_cost:,.2f}" if average_cost is not None else "Not set",
    )
    col3.metric(
        "Gain per unit",
        f"{gain_per_unit:,.2f}" if gain_per_unit is not None else "Not set",
        f"{gain_pct:.2%}" if gain_pct is not None else None,
    )
    col4.metric(
        "Quantity",
        f"{total_quantity:,.4f}" if total_quantity is not None else "Not set",
    )

    col5, col6, col7 = st.columns(3)
    col5.metric(
        "Principal value",
        f"{principal_value:,.2f}" if principal_value is not None else "Not set",
    )
    col6.metric(
        "Market value",
        f"{market_value:,.2f}" if market_value is not None else "Not set",
    )
    col7.metric(
        "Total gain",
        f"{total_gain:,.2f}" if total_gain is not None else "Not set",
        f"{total_return_pct:.2%}" if total_return_pct is not None else None,
    )

    render_total_gain_rate_donut(total_return_pct)
    render_price_vs_cost_chart(display_prices, average_cost, transactions, prices)
    render_average_volume_chart(symbol, display_prices)
    render_position_value_chart(display_prices, transactions, target_cagr)
    render_position_total_value_chart(display_prices, transactions, target_cagr)

    if not transactions.empty:
        st.subheader("Transaction History")
        st.dataframe(transactions, width="stretch", hide_index=True)
    else:
        st.info("No purchase history found.")

    if show_rows:
        st.subheader("Price Rows")
        st.dataframe(display_prices, width="stretch", hide_index=True)


def render_market_research_page(price_schema: str) -> None:
    try:
        tracked = load_tracked_market_symbols(price_schema)
        quote_snapshots = load_latest_quote_snapshots(price_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    if tracked.empty:
        st.warning("No tracked market symbols found.")
        return

    tracked = tracked.sort_values("symbol")
    symbols = tracked["symbol"].dropna().astype(str).tolist()

    controls_col, _ = st.columns([1, 2])
    with controls_col:
        symbol = st.selectbox("Symbol", symbols)
        history_window_label = st.selectbox(
            "History window",
            list(HISTORY_WINDOW_OPTIONS.keys()),
            index=list(HISTORY_WINDOW_OPTIONS.keys()).index("180 Days"),
            key="watchlist_history_window",
        )
    metadata = calc.select_market_research_page_metadata(symbol, tracked)

    lookback_days = HISTORY_WINDOW_OPTIONS[history_window_label]
    display_start_date = (
        calc.calculate_research_comparison_page_start_date(lookback_days)
    )
    start_date = calc.calculate_asset_page_start_date(EMA_HISTORY_DAYS, display_start_date)
    try:
        prices = load_prices(price_schema, symbol, start_date)
    except RuntimeError as error:
        st.error(str(error))
        return

    st.subheader(f"{symbol} - {metadata.get('name', symbol)}")
    if prices.empty:
        st.info(
            f"No price rows found for {symbol}. Run backfill_recent_prices.py for this symbol."
        )
        return

    display_prices = calc.select_market_research_page_display_prices(display_start_date, prices)
    if display_prices.empty:
        st.info(f"No price rows found for {symbol} in the selected window.")
        return

    latest = prices.iloc[-1]
    quote_snapshot = calc.select_market_research_page_quote_snapshot(quote_snapshots, symbol)
    quote_row = quote_snapshot.iloc[0] if not quote_snapshot.empty else None

    latest_close = (
        float(quote_row["latest_close"])
        if quote_row is not None and not pd.isna(quote_row["latest_close"])
        else float(latest["close"])
    )
    latest_date = latest["price_date"].date().isoformat()
    latest_volume = (
        quote_row["volume"]
        if quote_row is not None and "volume" in quote_row and not pd.isna(quote_row["volume"])
        else latest["volume"] if "volume" in latest else None
    )
    average_volume = (
        calc.calculate_market_research_page_average_volume(prices, quote_row)
    )
    manual_pe_ratio = metadata.get("manual_pe_ratio")
    pe_ratio = (
        manual_pe_ratio
        if manual_pe_ratio is not None and not pd.isna(manual_pe_ratio)
        else quote_row["pe_ratio"] if quote_row is not None else None
    )
    pe_updated_on = metadata.get("manual_pe_updated_on")
    manual_beta = metadata.get("manual_beta")
    beta = (
        manual_beta
        if manual_beta is not None and not pd.isna(manual_beta)
        else quote_row["beta"] if quote_row is not None else None
    )
    beta_updated_on = metadata.get("manual_beta_updated_on")

    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("Latest close", f"{latest_close:,.2f}", latest_date)
    col2.metric("Volume", format_optional_int(latest_volume))
    col3.metric("Avg volume", format_optional_int(average_volume))
    render_metric_with_update_date(col4, "PE", pe_ratio, pe_updated_on)
    render_metric_with_update_date(col5, "Beta", beta, beta_updated_on)
    st.caption(
        "Quote metrics come from the latest market.asset_quote_snapshots row when "
        "available. Daily price rows are used as fallback for close and volume. "
        "PE and beta are manually maintained on the watchlist."
    )

    render_market_price_chart(symbol, display_prices)
    render_average_volume_chart(symbol, display_prices)


def render_net_worth_page(portfolio_schema: str) -> None:
    try:
        rows = load_monthly_snapshots(portfolio_schema)
        accounts = load_accounts(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return
    accounts = accounts[~accounts.get("is_paper_trading", pd.Series(False, index=accounts.index)).fillna(False)]
    today = pd.Timestamp(datetime.now(VANCOUVER_TZ).date())
    if not rows.empty:
        rows = rows.copy()
        rows["month_end"] = pd.to_datetime(rows["month_end_date"])
        rows = calc.select_net_worth_page_rows(rows, today)
    live = calc.calculate_net_worth_page_live(accounts, today)
    rows = pd.concat([rows, live], ignore_index=True).sort_values("month_end")
    st.metric("Latest Net Worth", f"{float(live.iloc[0]['net_worth']):,.2f}")
    st.caption("Net worth = total balance of real accounts, including uninvested cash. Paper accounts are excluded. Amounts use account currencies without FX conversion.")
    st.altair_chart(alt.Chart(rows).mark_line(point=True).encode(
        x=alt.X("month_end:T", title=None), y=alt.Y("net_worth:Q", title="Net worth", scale=alt.Scale(zero=False)),
        tooltip=[alt.Tooltip("month_end:T", title="Date"), alt.Tooltip("net_worth:Q", format=",.2f")],
    ).properties(height=420), width="stretch")


def render_investment_income_page(portfolio_schema: str) -> None:
    """Read-only investment-income history from monthly snapshots."""
    try:
        snapshots = load_monthly_snapshots(portfolio_schema)
        accounts = load_accounts(portfolio_schema)
        transactions = load_holding_transactions_current(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    history = snapshots.copy()
    if not history.empty:
        history["month_end"] = pd.to_datetime(
            history.get("month_end_date"), errors="coerce"
        )
        history = history.dropna(
            subset=["month_end", "net_worth", "principal_value"]
        ).copy()
        history["investment_income"] = (
            calc.calculate_investment_income_page_history_investment_income(history)
        )
        history["month_label"] = history["month_end"].dt.strftime("%Y %b")
        history["is_live"] = False

    live = build_account_income_row(accounts, transactions)
    if not live.empty:
        live["investment_income"] = calc.calculate_investment_income_page_live_investment_income(live)
        if not history.empty:
            history = calc.select_investment_income_page_history(history, live)
        rows = pd.concat([history, live], ignore_index=True)
    else:
        rows = history
    if rows.empty:
        st.info("No investment-income data is available yet.")
        return

    rows = rows.sort_values("month_end").reset_index(drop=True)
    if "is_live" not in rows:
        rows["is_live"] = False
    rows["monthly_income_change"] = calc.calculate_investment_income_page_rows_monthly_income_change(rows)
    # Older snapshot rows may lack this flag, so concat can infer an
    # object/integer dtype. Normalize it before using `~` as a row mask.
    is_live = rows["is_live"].astype("boolean").fillna(False)
    completed_rows = rows.loc[~is_live].copy()
    last_completed = completed_rows.iloc[-1] if not completed_rows.empty else None
    current_row = rows.iloc[-1]

    col1, col2, col3 = st.columns(3)
    col1.metric(
        "All-time investment income",
        f"{current_row.investment_income:,.2f}",
    )
    col2.metric(
        "Last month investment income growth",
        "Not available"
        if last_completed is None or pd.isna(last_completed.monthly_income_change)
        else f"{last_completed.monthly_income_change:,.2f}",
    )
    col3.metric(
        "This month investment income growth",
        "Not available"
        if pd.isna(current_row.monthly_income_change)
        else f"{current_row.monthly_income_change:,.2f}",
    )

    palette = chart_palette()
    change_rows = rows.dropna(subset=["monthly_income_change"]).copy()
    st.subheader("Monthly Change vs Prior Month")
    if change_rows.empty:
        st.info("At least two months are needed to show a monthly change.")
    else:
        change_chart = (
            alt.Chart(change_rows)
            .mark_line(color=palette["actual"], point=True, strokeWidth=2.8)
            .encode(
                x=alt.X(
                    "month_label:N",
                    sort=rows["month_label"].tolist(),
                    title=None,
                    axis=alt.Axis(labelAngle=-35),
                ),
                y=alt.Y(
                    "monthly_income_change:Q",
                    title="Change vs prior month",
                    scale=alt.Scale(zero=True),
                ),
                tooltip=[
                    alt.Tooltip("month_label:N", title="Month"),
                    alt.Tooltip(
                        "monthly_income_change:Q",
                        title="Change vs prior month",
                        format=",.2f",
                    ),
                    alt.Tooltip(
                        "investment_income:Q", title="Investment income", format=",.2f"
                    ),
                ],
            )
            .properties(height=360)
        )
        st.altair_chart(change_chart, width="stretch")

    st.subheader("Cumulative Investment Income")
    income_chart = (
        alt.Chart(rows)
        .mark_line(color=palette["target_growth"], point=True, strokeWidth=2.8)
        .encode(
            x=alt.X(
                "month_label:N",
                sort=rows["month_label"].tolist(),
                title=None,
                axis=alt.Axis(labelAngle=-35),
            ),
            y=alt.Y(
                "investment_income:Q",
                title="Investment income",
                scale=alt.Scale(zero=False),
            ),
            tooltip=[
                alt.Tooltip("month_label:N", title="Month"),
                alt.Tooltip("net_worth:Q", title="Net worth", format=",.2f"),
                alt.Tooltip("principal_value:Q", title="Principal", format=",.2f"),
                alt.Tooltip(
                    "investment_income:Q", title="Investment income", format=",.2f"
                ),
                alt.Tooltip(
                    "monthly_income_change:Q", title="Change vs prior month", format=",.2f"
                ),
            ],
        )
        .properties(height=420)
    )
    st.altair_chart(income_chart, width="stretch")
    st.caption(
        "Investment income = snapshot net worth − snapshot net contributed principal. "
        "All-time income includes the current live balance; the two growth metrics compare income with the preceding month."
    )


def render_placeholder_section(
    section: str,
    price_schema: str | None = None,
    portfolio_schema: str | None = None,
) -> None:
    subpages = SECTION_SUBPAGES[section]
    for tab, subpage in zip(st.tabs(subpages), subpages):
        with tab:
            render_section_subpage(section, subpage, price_schema, portfolio_schema)


def render_section_subpage(
    section: str,
    subpage: str,
    price_schema: str | None = None,
    portfolio_schema: str | None = None,
) -> None:
    if section == SECTION_RESEARCH and subpage == "Comparison":
        if price_schema is None:
            st.info("Price schema is not configured.")
            return
        render_research_comparison_page(price_schema)
        return

    if section == SECTION_RESEARCH and subpage == "Watchlist":
        if price_schema is None:
            st.info("Price schema is not configured.")
            return
        render_market_research_page(price_schema)
        return

    if section == SECTION_OVERVIEW and subpage == "Portfolio Triangles":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        st.subheader(f"{section} - Portfolio Triangles")
        render_portfolio_triangles_overview(portfolio_schema)
        return

    if section == SECTION_OVERVIEW and subpage == "Investment Triangle":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        st.subheader(f"{section} - Investment Triangle")
        render_global_investment_triangle(portfolio_schema)
        return

    if section == SECTION_OVERVIEW and subpage == "Return vs Inflation":
        if price_schema is None:
            st.info("Price schema is not configured.")
            return
        st.subheader(f"{section} - Return vs Inflation")
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        render_return_vs_inflation_page(price_schema, portfolio_schema)
        return

    if section == SECTION_OVERVIEW and subpage == "Net Worth":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        st.subheader(f"{section} - Net Worth")
        render_net_worth_page(portfolio_schema)
        return

    if section == SECTION_OVERVIEW and subpage == "Investment Income":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        st.subheader(f"{section} - Investment Income")
        render_investment_income_page(portfolio_schema)
        return

    if subpage == "Investment Triangle":
        render_investment_triangle_placeholder(section)
        return

    if section == SECTION_OVERVIEW and subpage == "Portfolio Overview":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        st.subheader(f"{section} - Portfolio Overview")
        render_global_portfolio_overview(portfolio_schema)
        return

    if section == SECTION_ACCOUNTS_TAX and subpage == "Account Details":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        try:
            accounts = load_accounts(portfolio_schema)
        except RuntimeError as error:
            st.error(str(error))
            return

        st.subheader("Account Allocation")
        render_account_allocation(accounts)

        st.subheader("Account Balances")
        render_account_balance_chart(accounts)
        return

    if section == SECTION_ACCOUNTS_TAX and subpage == "Tax Benefit Details":
        if portfolio_schema is None:
            st.info("Portfolio schema is not configured.")
            return
        try:
            accounts = load_accounts(portfolio_schema)
            room_status = load_registered_account_room_status(portfolio_schema)
        except RuntimeError as error:
            st.error(str(error))
            return

        render_tax_benefit_details(accounts, room_status)
        return

    st.subheader(subpage)
    st.info("Placeholder. This dashboard section is ready for future data and charts.")


def render_investment_triangle_placeholder(context: str) -> None:
    st.subheader(f"{context} - Investment Triangle")
    st.info("Placeholder. Radar chart for return, liquidity, and risk.")

    st.subheader("Yield Rate / Return Rate Allocation")
    st.info("Placeholder. This section is ready for return and yield allocation data.")

    st.subheader("Liquidity Allocation")
    st.info("Placeholder. This section is ready for liquidity allocation data.")

    st.subheader("Risk Allocation")
    st.info("Placeholder. This section is ready for risk allocation data.")


def build_portfolio_target_vs_actual_comparison(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> pd.DataFrame:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
        plans = load_asset_allocation_plans(
            portfolio_schema,
            portfolio_id=int(portfolio["id"]),
        )
    except RuntimeError as error:
        st.error(str(error))
        return pd.DataFrame()

    return calc.public_portfolio_target_vs_actual_data(portfolio, holding_values, plans)


def render_portfolio_funding_progress(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    comparison = build_portfolio_target_vs_actual_comparison(portfolio, portfolio_schema)
    if comparison.empty:
        st.info("No target or actual allocation values found for this portfolio.")
        return

    portfolio_name = str(portfolio["name"])
    target_value = calc.calculate_portfolio_target_vs_actual_allocation_total_target(comparison)
    actual_value = calc.calculate_portfolio_target_vs_actual_allocation_total_actual(comparison)
    gap_value = calc.funding_shortfall(actual_value, target_value)
    progress_pct = calc.calculate_portfolio_funding_progress_progress_pct_2(actual_value, target_value)
    time_progress_pct = time_progress_against_max_horizon(portfolio)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Target value", f"{target_value:,.2f}")
    col2.metric("Actual value", f"{actual_value:,.2f}")
    col3.metric("Funding progress", calc.funding_progress_label(progress_pct))
    col4.metric(
        "Time progress",
        calc.time_progress_label(time_progress_pct),
    )
    st.caption(f"{portfolio_name} funding gap: {gap_value:,.2f}")

    chart_data = calc.calculate_portfolio_funding_progress_chart_data(actual_value, gap_value)
    render_labeled_donut_chart(
        values=chart_data,
        category_field="segment",
        value_field="value",
        label_text=calc.funding_progress_donut_label(progress_pct),
        color_range=["#0f766e", "#d1d5db"],
        tooltip=[
            alt.Tooltip("segment:N", title="Segment"),
            alt.Tooltip("value:Q", title="Value", format=",.2f"),
        ],
        height=320,
    )
    chart_legend([("Funded", "#0f766e"), ("Gap", "#d1d5db")])


def render_portfolio_target_vs_actual_allocation(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    comparison = build_portfolio_target_vs_actual_comparison(portfolio, portfolio_schema)
    if comparison.empty:
        st.info("No target or actual allocation values found for this portfolio.")
        return

    chart_data = comparison[
        ["asset_type_label", "target_value", "actual_value"]
    ].melt(
        id_vars="asset_type_label",
        value_vars=["target_value", "actual_value"],
        var_name="metric",
        value_name="value",
    )
    chart_data["metric"] = chart_data["metric"].map(
        {"target_value": "Target", "actual_value": "Actual"}
    )
    st.altair_chart(
        alt.Chart(chart_data)
        .mark_bar()
        .encode(
            y=alt.Y("asset_type_label:N", title="Asset type"),
            x=alt.X("value:Q", title="Value"),
            color=alt.Color("metric:N", title=None),
            yOffset=alt.YOffset("metric:N"),
            tooltip=[
                alt.Tooltip("asset_type_label:N", title="Asset type"),
                alt.Tooltip("metric:N", title="Metric"),
                alt.Tooltip("value:Q", title="Value", format=",.2f"),
            ],
        )
        .properties(height=calc.calculate_portfolio_target_vs_actual_allocation_chart_height(comparison)),
        width="stretch",
    )
    st.dataframe(
        comparison,
        width="stretch",
        hide_index=True,
        column_config={
            "asset_type_label": "Asset type",
            "target_value": st.column_config.NumberColumn("Target value", format="%.2f"),
            "actual_value": st.column_config.NumberColumn("Actual value", format="%.2f"),
            "variance_value": st.column_config.NumberColumn("Gap", format="%.2f"),
            "target_pct_display": st.column_config.NumberColumn(
                "Target allocation",
                format="%.2f%%",
            ),
            "actual_pct_display": st.column_config.NumberColumn(
                "Actual allocation",
                format="%.2f%%",
            ),
        },
        column_order=[
            "asset_type_label",
            "target_value",
            "actual_value",
            "variance_value",
            "target_pct_display",
            "actual_pct_display",
        ],
    )


def render_portfolio_asset_type_allocation(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    portfolio_holdings = calc.select_load_active_portfolio_holdings_with_allocation_portfolio_holdings(holding_values, portfolio)
    if portfolio_holdings.empty:
        st.info("No active holdings found for this portfolio.")
        return

    portfolio_holdings = add_allocation_value(portfolio_holdings)
    portfolio_holdings = calc.select_portfolio_asset_type_allocation_portfolio_holdings(portfolio_holdings)
    if portfolio_holdings.empty:
        st.info("No positive allocation values found for this portfolio.")
        render_allocation_diagnostics(holding_values)
        return

    allocation = (
        calc.calculate_portfolio_asset_type_allocation_allocation_2(portfolio_holdings)
    )
    total_value = calc.calculate_portfolio_asset_type_allocation_total_value(allocation)
    allocation["allocation_pct_display"] = calc.calculate_portfolio_asset_type_allocation_allocation_allocation_pct_display(allocation, total_value)
    labels = allocation["asset_type_label"].dropna().astype(str).tolist()
    colors = label_color_map(labels)

    st.altair_chart(
        alt.Chart(allocation)
        .mark_arc(innerRadius=58, outerRadius=130)
        .encode(
            theta=alt.Theta("allocation_value:Q", stack=True),
            color=alt.Color(
                "asset_type_label:N",
                title=None,
                legend=None,
                scale=alt.Scale(
                    domain=list(colors.keys()),
                    range=list(colors.values()),
                ),
            ),
            tooltip=[
                alt.Tooltip("asset_type_label:N", title="Asset type"),
                alt.Tooltip("allocation_value:Q", title="Allocation value", format=",.2f"),
                alt.Tooltip("allocation_pct_display:Q", title="Allocation", format=".2f"),
            ],
        )
        .properties(height=380),
        width="stretch",
    )
    chart_legend([(label, colors[label]) for label in labels])
    st.dataframe(
        allocation,
        width="stretch",
        hide_index=True,
        column_config={
            "asset_type_label": "Asset type",
            "allocation_value": st.column_config.NumberColumn(
                "Allocation value",
                format="%.2f",
            ),
            "allocation_pct_display": st.column_config.NumberColumn(
                "Allocation",
                format="%.2f%%",
            ),
        },
    )
    st.markdown(f"### {PORTFOLIO_TAB_TARGET_VS_ACTUAL}")
    render_portfolio_target_vs_actual_allocation(portfolio, portfolio_schema)


def render_global_asset_type_allocation(portfolio_schema: str) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    active_holdings = calc.select_transactions_page_active_holding_values(holding_values)
    if active_holdings.empty:
        st.info("No active holdings found across portfolios.")
        return

    active_holdings = add_allocation_value(active_holdings)
    active_holdings = calc.select_global_asset_type_allocation_active_holdings_2(active_holdings)
    if active_holdings.empty:
        st.info("No positive allocation values found across portfolios.")
        return

    allocation = (
        calc.calculate_global_asset_type_allocation_allocation_3(active_holdings)
    )
    total_value = calc.calculate_portfolio_asset_type_allocation_total_value(allocation)
    allocation["allocation_pct_display"] = calc.calculate_portfolio_asset_type_allocation_allocation_allocation_pct_display(allocation, total_value)
    labels = allocation["asset_type_label"].dropna().astype(str).tolist()
    colors = label_color_map(labels)

    st.altair_chart(
        alt.Chart(allocation)
        .mark_arc(innerRadius=58, outerRadius=130)
        .encode(
            theta=alt.Theta("allocation_value:Q", stack=True),
            color=alt.Color(
                "asset_type_label:N",
                title=None,
                legend=None,
                scale=alt.Scale(
                    domain=list(colors.keys()),
                    range=list(colors.values()),
                ),
            ),
            tooltip=[
                alt.Tooltip("asset_type_label:N", title="Asset type"),
                alt.Tooltip("allocation_value:Q", title="Allocation value", format=",.2f"),
                alt.Tooltip("allocation_pct_display:Q", title="Allocation", format=".2f"),
                alt.Tooltip("portfolio_count:Q", title="Portfolios", format=",.0f"),
                alt.Tooltip("holding_count:Q", title="Holdings", format=",.0f"),
            ],
        )
        .properties(height=380),
        width="stretch",
    )
    chart_legend([(label, colors[label]) for label in labels])
    st.dataframe(
        allocation,
        width="stretch",
        hide_index=True,
        column_config={
            "asset_type_label": "Asset type",
            "allocation_value": st.column_config.NumberColumn(
                "Allocation value",
                format="%.2f",
            ),
            "allocation_pct_display": st.column_config.NumberColumn(
                "Allocation",
                format="%.2f%%",
            ),
            "portfolio_count": st.column_config.NumberColumn("Portfolios", format="%d"),
            "holding_count": st.column_config.NumberColumn("Holdings", format="%d"),
        },
    )


def render_portfolio_holding_allocation(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        return

    portfolio_holdings = calc.select_load_active_portfolio_holdings_with_allocation_portfolio_holdings(holding_values, portfolio)
    if portfolio_holdings.empty:
        st.info("No active holdings found for this portfolio.")
        return

    portfolio_holdings = add_allocation_value(portfolio_holdings)
    portfolio_holdings = calc.select_portfolio_asset_type_allocation_portfolio_holdings(portfolio_holdings)
    if portfolio_holdings.empty:
        st.info("No positive allocation values found for this portfolio.")
        return

    portfolio_holdings["holding_label"] = portfolio_holdings.apply(holdings_display_name, axis=1)
    portfolio_holdings["asset_type_label"] = portfolio_holdings["asset_type"].map(
        PORTFOLIO_ASSET_TYPES
    ).fillna(portfolio_holdings["asset_type"])
    allocation = portfolio_holdings[
        [
            "holding_label",
            "asset_name",
            "ticker",
            "asset_type_label",
            "allocation_value",
            "current_value",
        ]
    ].sort_values("allocation_value", ascending=False)
    total_value = calc.calculate_portfolio_asset_type_allocation_total_value(allocation)
    allocation["allocation_pct_display"] = calc.calculate_portfolio_asset_type_allocation_allocation_allocation_pct_display(allocation, total_value)
    labels = allocation["holding_label"].dropna().astype(str).tolist()
    colors = label_color_map(labels)

    st.altair_chart(
        alt.Chart(allocation)
        .mark_arc(innerRadius=58, outerRadius=130)
        .encode(
            theta=alt.Theta("allocation_value:Q", stack=True),
            color=alt.Color(
                "holding_label:N",
                title=None,
                legend=None,
                scale=alt.Scale(
                    domain=list(colors.keys()),
                    range=list(colors.values()),
                ),
            ),
            tooltip=[
                alt.Tooltip("holding_label:N", title="Holding"),
                alt.Tooltip("asset_name:N", title="Asset"),
                alt.Tooltip("asset_type_label:N", title="Asset type"),
                alt.Tooltip("allocation_value:Q", title="Allocation value", format=",.2f"),
                alt.Tooltip("current_value:Q", title="Current value", format=",.2f"),
                alt.Tooltip("allocation_pct_display:Q", title="Allocation", format=".2f"),
            ],
        )
        .properties(height=380),
        width="stretch",
    )
    chart_legend([(label, colors[label]) for label in labels])
    st.dataframe(
        allocation,
        width="stretch",
        hide_index=True,
        column_config={
            "holding_label": "Holding",
            "asset_name": "Asset",
            "ticker": "Ticker",
            "asset_type_label": "Asset type",
            "allocation_value": st.column_config.NumberColumn(
                "Allocation value",
                format="%.2f",
            ),
            "current_value": st.column_config.NumberColumn("Value", format="%.2f"),
            "allocation_pct_display": st.column_config.NumberColumn(
                "Allocation",
                format="%.2f%%",
            ),
        },
    )


def render_portfolio_triangle_planning_state(
    preference_targets: pd.DataFrame,
    allocation_plans: pd.DataFrame,
    *,
    has_holdings: bool = False,
    current_value: float | None = None,
) -> None:
    target_row = preference_targets.iloc[0] if not preference_targets.empty else None
    target_scores = calc.investment_triangle_target_scores(target_row)
    allocation_row = allocation_plans.iloc[0] if not allocation_plans.empty else None
    target_value = calc.calculate_portfolio_investment_triangle_target_value(
        calc.ASSET_PLAN_COLUMNS, allocation_row
    )
    current_cols = st.columns(4)
    current_cols[0].metric("Current portfolio value", f"{current_value:,.2f}" if current_value is not None else "No holdings yet")
    for col, label in zip(current_cols[1:], ["Weighted risk", "Weighted liquidity", "Weighted return"]):
        col.metric(label, "Not scored yet" if has_holdings else "No holdings yet")
    target_cols = st.columns(4)
    target_cols[0].metric("Target portfolio value", f"{target_value:,.2f}" if allocation_row is not None else "Not set")
    for col, axis in zip(target_cols[1:], ["Risk", "Liquidity", "Return"]):
        score = calc.select_portfolio_investment_triangle_axis_score(axis, target_scores)
        col.metric(f"Target {axis.lower()}", f"{float(score.iloc[0]):.1f}" if not score.empty else "Not set")
    components.html(
        calc.svg_triangle_radar(pd.DataFrame(columns=["axis", "score"]), target_scores),
        height=430,
        scrolling=False,
    )
    if target_scores.empty:
        st.info("No targets set yet. Set risk, liquidity, and return targets in Portfolio Planning > Portfolio Preference Targets.")
    else:
        st.caption("Target planning preview. Current scores will appear once funded holdings have scores.")
    st.info("Holdings are not scored yet." if has_holdings else "No funded holdings yet. You can set and preview your portfolio targets before adding money.")
    for label in ["Return", "Liquidity", "Risk"]:
        st.subheader(f"{label} Allocation")
        st.info("Not scored yet." if has_holdings else "No holdings yet.")


def render_portfolio_investment_triangle(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
        allocation_plans = load_asset_allocation_plans(portfolio_schema, portfolio_id=int(portfolio["id"]))
        preference_targets = load_portfolio_preference_targets(
            portfolio_schema,
            portfolio_id=int(portfolio["id"]),
        )
    except RuntimeError as error:
        st.error(str(error))
        return

    portfolio_holdings = (
        calc.select_load_active_portfolio_holdings_with_allocation_portfolio_holdings(holding_values, portfolio)
        if not holding_values.empty else holding_values
    )
    if portfolio_holdings.empty:
        render_portfolio_triangle_planning_state(preference_targets, allocation_plans)
        return

    portfolio_holdings = add_allocation_value(portfolio_holdings)
    portfolio_holdings = calc.select_portfolio_asset_type_allocation_portfolio_holdings(portfolio_holdings)
    if portfolio_holdings.empty:
        render_portfolio_triangle_planning_state(preference_targets, allocation_plans)
        return
    scored = portfolio_holdings[
        portfolio_holdings[["risk_score", "liquidity_score", "return_score"]]
        .notna()
        .any(axis=1)
    ].copy()
    if scored.empty:
        render_portfolio_triangle_planning_state(
            preference_targets, allocation_plans, has_holdings=True,
            current_value=calc.calculate_portfolio_investment_triangle_total_value(portfolio_holdings),
        )
        return

    total_value = calc.calculate_portfolio_investment_triangle_total_value(portfolio_holdings)
    def weighted_average(column: str) -> float:
        valid = scored[scored[column].notna()].copy()
        if valid.empty:
            return 0.0
        return calc.value_weighted_metric(column, valid)

    weighted_scores = pd.DataFrame(
        [
            {"axis": "Risk", "score": weighted_average("risk_score")},
            {"axis": "Liquidity", "score": weighted_average("liquidity_score")},
            {"axis": "Return", "score": weighted_average("return_score")},
        ]
    )
    target_row = preference_targets.iloc[0] if not preference_targets.empty else None
    target_scores = pd.DataFrame(
        [
            {"axis": "Risk", "score": target_row.get("target_risk_score")},
            {"axis": "Liquidity", "score": target_row.get("target_liquidity_score")},
            {"axis": "Return", "score": target_row.get("target_return_score")},
        ]
    ) if target_row is not None else pd.DataFrame(columns=["axis", "score"])
    target_scores = target_scores[target_scores["score"].notna()].copy()

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Current portfolio value", f"{total_value:,.2f}")
    col2.metric(
        "Weighted risk",
        calc.select_portfolio_investment_triangle_value(weighted_scores),
    )
    col3.metric(
        "Weighted liquidity",
        calc.select_portfolio_investment_triangle_value_2(weighted_scores),
    )
    col4.metric(
        "Weighted return",
        calc.select_portfolio_investment_triangle_value_3(weighted_scores),
    )
    components.html(
        calc.svg_triangle_radar(weighted_scores, target_scores if not target_scores.empty else None),
        height=430,
        scrolling=False,
    )

    detail_rows = scored.assign(
        holding_label=scored.apply(holdings_display_name, axis=1),
        asset_type_label=scored["asset_type"].map(PORTFOLIO_ASSET_TYPES).fillna(scored["asset_type"]),
    ).sort_values("allocation_value", ascending=False)
    st.dataframe(
        detail_rows[
            [
                "holding_label",
                "asset_type_label",
                "risk_score",
                "liquidity_score",
                "return_score",
                "allocation_value",
            ]
        ],
        width="stretch",
        hide_index=True,
        column_config={
            "holding_label": "Holding",
            "asset_type_label": "Asset type",
            "risk_score": st.column_config.NumberColumn("Risk", format="%.1f"),
            "liquidity_score": st.column_config.NumberColumn("Liquidity", format="%.1f"),
            "return_score": st.column_config.NumberColumn("Return", format="%.1f"),
            "allocation_value": st.column_config.NumberColumn(
                "Current value",
                format="%.2f",
            ),
        },
    )


def render_portfolio_planning_read_only(
    portfolio: pd.Series,
    portfolio_schema: str,
) -> None:
    try:
        plans = load_asset_allocation_plans(
            portfolio_schema,
            portfolio_id=int(portfolio["id"]),
        )
        preference_targets = load_portfolio_preference_targets(
            portfolio_schema,
            portfolio_id=int(portfolio["id"]),
        )
    except RuntimeError as error:
        st.error(str(error))
        return

    plan_row = plans.iloc[0] if not plans.empty else None
    pref_row = preference_targets.iloc[0] if not preference_targets.empty else None

    st.subheader(f"{portfolio['name']} - Portfolio Planning")
    st.caption("Read-only planning targets exported from the private dashboard.")

    st.markdown("### Portfolio Preference Targets")
    if pref_row is None:
        st.info("No portfolio preference targets found.")
    else:
        col1, col2, col3 = st.columns(3)
        col1.metric(
            "Target risk",
            format_optional_number(pref_row.get("target_risk_score"), 1),
        )
        col2.metric(
            "Target liquidity",
            format_optional_number(pref_row.get("target_liquidity_score"), 1),
        )
        col3.metric(
            "Target return",
            format_optional_number(pref_row.get("target_return_score"), 1),
        )
        if pref_row.get("notes") and not pd.isna(pref_row.get("notes")):
            st.caption(str(pref_row.get("notes")))

    st.markdown("### Allocation Plan")
    if plan_row is None:
        st.info("No allocation plan found.")
        return

    allocation_rows = pd.DataFrame(
        [
            {
                "asset_type": label,
                "target_value": float(plan_row.get(asset_type) or 0.0),
            }
            for asset_type, label in PORTFOLIO_ASSET_TYPES.items()
            if not pd.isna(plan_row.get(asset_type)) and float(plan_row.get(asset_type) or 0.0) > 0
        ]
    )
    if allocation_rows.empty:
        st.info("No non-zero target allocation values found.")
    else:
        st.dataframe(
            allocation_rows,
            width="stretch",
            hide_index=True,
            column_config={
                "asset_type": "Asset type",
                "target_value": st.column_config.NumberColumn(
                    "Target value",
                    format="%.2f",
                ),
            },
        )
    if plan_row.get("notes") and not pd.isna(plan_row.get("notes")):
        st.caption(str(plan_row.get("notes")))


def render_assets_section(
    price_schema: str,
    portfolio_schema: str,
) -> None:
    type_allocation_tab, details_tab = st.tabs(["Type Allocation", "Details"])

    with type_allocation_tab:
        st.subheader("Asset Type Allocation")
        render_global_asset_type_allocation(portfolio_schema)

    with details_tab:
        try:
            assets = load_assets(price_schema)
        except RuntimeError as error:
            st.error(str(error))
            st.stop()

        if assets.empty:
            st.info("No assets found yet.")
            st.stop()

        symbols = assets["symbol"].dropna().astype(str).sort_values().tolist()
        controls_col, _ = st.columns([1, 2])
        with controls_col:
            selected_symbol = st.selectbox("Asset", symbols, key="assets_detail_symbol")
            history_window_label = st.selectbox(
                "History window",
                list(HISTORY_WINDOW_OPTIONS.keys()),
                index=list(HISTORY_WINDOW_OPTIONS.keys()).index("180 Days"),
                key="assets_detail_history_window",
            )
            target_cagr_pct = st.number_input(
                "Target CAGR",
                min_value=-50.0,
                max_value=50.0,
                value=calc.calculate_assets_section_target_cagr_pct(),
                step=0.5,
                format="%.1f",
                key="assets_detail_target_cagr",
            )
            show_rows = st.checkbox(
                "Show raw rows",
                value=False,
                key="assets_detail_show_rows",
            )

        lookback_days = HISTORY_WINDOW_OPTIONS[history_window_label]
        render_asset_page(
            price_schema,
            portfolio_schema,
            assets,
            lookback_days,
            calc.target_cagr_ratio(target_cagr_pct),
            show_rows,
            selected_symbol,
        )


def render_simple_placeholder_page(
    page: str,
    price_schema: str,
    portfolio_schema: str,
) -> None:
    if page == SECTION_ASSETS:
        render_assets_section(price_schema, portfolio_schema)
        return

    st.subheader(page)
    st.info("Placeholder. This dashboard page is ready for future data and charts.")


def render_portfolio_placeholder_page(
    portfolio: pd.Series,
    price_schema: str,
    portfolio_schema: str,
) -> None:
    portfolio_page = str(portfolio["name"])
    render_portfolio_metadata_summary(portfolio)

    for tab, subpage in zip(st.tabs(PORTFOLIO_SUBPAGES), PORTFOLIO_SUBPAGES):
        with tab:
            if subpage == PORTFOLIO_TAB_PROGRESS:
                st.subheader(f"{portfolio_page} - {subpage}")
                render_portfolio_funding_progress(portfolio, portfolio_schema)
                continue

            if subpage == PORTFOLIO_TAB_RETURN_VS_INFLATION:
                st.subheader(f"{portfolio_page} - {subpage}")
                try:
                    current_holdings = calc.select_portfolio_return_vs_inflation_portfolio_holdings(
                        load_holding_current_values(portfolio_schema), portfolio
                    )
                except RuntimeError as error:
                    st.error(str(error))
                    continue
                st.metric("Current weighted expected return rate", calc.format_optional_percent_value(
                    calc.current_expected_return_rate(current_holdings)
                ))
                st.caption("Expected annual rate from current active holdings; this is not realized investment performance.")
                st.info("Historical portfolio return-vs-inflation chart is not exported yet.")
                continue

            if subpage == PORTFOLIO_TAB_ASSET_ALLOCATION:
                st.subheader(f"{portfolio_page} - {subpage}")
                render_portfolio_asset_type_allocation(portfolio, portfolio_schema)
                continue

            if subpage == "Holding Allocation":
                st.subheader(f"{portfolio_page} - {subpage}")
                render_portfolio_holding_allocation(portfolio, portfolio_schema)
                continue

            if subpage == "Investment Triangle":
                render_portfolio_investment_triangle(portfolio, portfolio_schema)
                continue

            if subpage == "Portfolio Planning":
                render_portfolio_planning_read_only(portfolio, portfolio_schema)
                continue

            st.subheader(f"{portfolio_page} - {subpage}")
            st.info("Placeholder. This portfolio page is ready for future data and charts.")


def render_holdings_section(
    price_schema: str,
    portfolio_schema: str,
    assets: pd.DataFrame,
) -> None:
    try:
        holding_values = load_holding_current_values(portfolio_schema)
        holding_transactions = load_holding_transactions_current(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    principal_growth_tab, yield_rate_tab, details_tab = st.tabs(
        ["Principal vs Growth", "Expected Return Rate", "Details"]
    )

    with principal_growth_tab:
        st.subheader("Principal vs Growth")
        render_holdings_principal_vs_growth(holding_values, holding_transactions)

    with yield_rate_tab:
        st.subheader("Expected Return Rate")
        render_holdings_expected_return_rate(holding_values)

    try:
        all_holdings = load_holdings(portfolio_schema)
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    holding_symbols = holding_symbol_options(all_holdings)
    if not holding_symbols:
        st.info("No transaction history found yet.")
        st.stop()

    with details_tab:
        controls_col, _ = st.columns([1, 2])
        with controls_col:
            selected_symbol = st.selectbox(
                "Holding",
                holding_symbols,
                index=(
                    holding_symbols.index(DEFAULT_SYMBOL)
                    if DEFAULT_SYMBOL in holding_symbols
                    else 0
                ),
                key="holdings_detail_symbol",
            )
            if not selected_symbol:
                st.stop()

            history_window_label = st.selectbox(
                "History window",
                list(HISTORY_WINDOW_OPTIONS.keys()),
                index=list(HISTORY_WINDOW_OPTIONS.keys()).index("180 Days"),
                key="holdings_detail_history_window",
            )
            target_cagr_pct = calc.calculate_assets_section_target_cagr_pct()
            if selected_symbol != "CASH.TO":
                target_cagr_pct = st.number_input(
                    "Target CAGR",
                    min_value=-50.0,
                    max_value=50.0,
                    value=calc.calculate_assets_section_target_cagr_pct(),
                    step=0.5,
                    format="%.1f",
                    key="holdings_detail_target_cagr",
                )
            show_rows = st.checkbox(
                "Show raw rows",
                value=False,
                key="holdings_detail_show_rows",
            )

        lookback_days = HISTORY_WINDOW_OPTIONS[history_window_label]
        if selected_symbol == "CASH.TO":
            render_cash_page(price_schema, portfolio_schema, lookback_days, show_rows)
        else:
            render_asset_page(
                price_schema,
                portfolio_schema,
                assets,
                lookback_days,
                calc.target_cagr_ratio(target_cagr_pct),
                show_rows,
                selected_symbol,
            )


def main() -> None:
    st.set_page_config(
        page_title="Investment Dashboard",
        page_icon="",
        layout="wide",
    )
    require_supabase_auth()
    price_schema = get_setting("SUPABASE_PRICE_SCHEMA", DEFAULT_PRICE_SCHEMA)
    portfolio_schema = get_setting(
        "SUPABASE_PORTFOLIO_SCHEMA", DEFAULT_PORTFOLIO_SCHEMA
    )

    try:
        visible_portfolios = load_portfolios(portfolio_schema)
        portfolio_pages = portfolio_page_options(visible_portfolios)
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    section = sidebar(portfolio_pages)
    st.title(section)

    if section in SECTION_SUBPAGES:
        render_placeholder_section(section, price_schema, portfolio_schema)
        return

    if section in portfolio_pages:
        selected_portfolio = portfolio_metadata_by_name(visible_portfolios, section)
        if selected_portfolio is None:
            st.warning("Portfolio is no longer available.")
            st.stop()
        render_portfolio_placeholder_page(
            selected_portfolio,
            price_schema,
            portfolio_schema,
        )
        return

    if section == SECTION_ASSETS:
        render_simple_placeholder_page(section, price_schema, portfolio_schema)
        return

    if section != SECTION_HOLDINGS:
        st.stop()

    try:
        assets = load_assets(price_schema)
    except RuntimeError as error:
        st.error(str(error))
        st.stop()

    if assets.empty:
        st.warning("No assets found in Supabase.")
        st.stop()

    render_holdings_section(price_schema, portfolio_schema, assets)


if __name__ == "__main__":
    main()
