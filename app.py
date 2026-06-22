import io
import re
from datetime import date
from typing import Dict, Iterable, List, Optional, Set, Tuple

import pandas as pd
import streamlit as st

BD_OFFSET_HOURS = 6

PSP_CONFIG = {
    "AX": {"label": "Axcess", "bp_name": "Axcess", "default_tz": 0},
    "N_AU": {"label": "N_AU / SafeCharge AE", "bp_name": "SafeCharge", "default_tz": 3},
    "N_EU": {"label": "N_EU / SafeCharge EU", "bp_name": "SafeCharge", "default_tz": 3},
    "PayPal": {"label": "PayPal", "bp_name": "PayPal", "default_tz": 1},
    "PBL": {"label": "Payabl / Innatech", "bp_name": "Innatech", "default_tz": 0},
    "PS": {"label": "Paysafe", "bp_name": "Paysafe", "default_tz": 0},
    "TP": {"label": "Trust Payment", "bp_name": "TrustPayments", "default_tz": 0},
    "Zen": {"label": "Zen", "bp_name": "Zen", "default_tz": 0},
    "UL": {"label": "Unlimit / CardPay", "bp_name": "CardPay", "default_tz": 0},
}


def clean_col_name(col) -> str:
    return str(col).replace("\ufeff", "").replace('"', "").strip()


def clean_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [clean_col_name(c) for c in df.columns]
    return df


def read_csv_flexible(file) -> pd.DataFrame:
    file.seek(0)
    raw = file.read()
    if isinstance(raw, str):
        text = raw
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin1")
    try:
        df = pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str)
    except Exception:
        df = pd.read_csv(io.StringIO(text), dtype=str)
    return clean_columns(df)


def detect_header_row(raw: pd.DataFrame, required_markers: Iterable[str]) -> int:
    markers = {m.lower() for m in required_markers}
    for i in range(min(len(raw), 40)):
        row_values = {clean_col_name(x).lower() for x in raw.iloc[i].dropna().tolist()}
        if len(markers.intersection(row_values)) >= 2:
            return i
    return 0


def read_excel_flexible(file, required_markers: Iterable[str]) -> pd.DataFrame:
    file.seek(0)
    raw_bytes = file.read()
    raw = pd.read_excel(io.BytesIO(raw_bytes), header=None, dtype=str)
    header_row = detect_header_row(raw, required_markers)
    df = pd.read_excel(io.BytesIO(raw_bytes), header=header_row, dtype=str)
    return clean_columns(df).dropna(how="all")


def read_uploaded(file, psp_code: Optional[str] = None) -> pd.DataFrame:
    name = file.name.lower()
    if name.endswith((".xlsx", ".xls")):
        markers = ["Date", "Transaction ID", "Transaction Result"]
        if psp_code == "TP":
            markers = ["Reference", "Settle Status", "Order Reference"]
        elif psp_code == "UL":
            markers = ["Payment ID", "Status", "Payment date"]
        return read_excel_flexible(file, markers)
    return read_csv_flexible(file)


def find_col(df: pd.DataFrame, aliases: Iterable[str]) -> Optional[str]:
    normalized = {clean_col_name(c).lower(): c for c in df.columns}
    for alias in aliases:
        key = clean_col_name(alias).lower()
        if key in normalized:
            return normalized[key]
    return None


def series_or_blank(df: pd.DataFrame, aliases: Iterable[str]) -> pd.Series:
    col = find_col(df, aliases)
    if col is None:
        return pd.Series([pd.NA] * len(df), index=df.index, dtype="object")
    return df[col]


def normalize_text_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def to_number(s: pd.Series) -> pd.Series:
    cleaned = normalize_text_series(s)
    # European decimal format, e.g. 99,99 -> 99.99.
    euro_decimal = cleaned.str.contains(",", regex=False) & ~cleaned.str.contains(".", regex=False)
    cleaned.loc[euro_decimal] = cleaned.loc[euro_decimal].str.replace(",", ".", regex=False)
    # Thousands separator format, e.g. 1,278,907.56 -> 1278907.56.
    cleaned.loc[~euro_decimal] = cleaned.loc[~euro_decimal].str.replace(",", "", regex=False)
    return pd.to_numeric(cleaned, errors="coerce")


def parse_dt_utc(value_series: pd.Series, source_tz_offset_hours: int = 0, dayfirst: bool = False) -> pd.Series:
    dt = pd.to_datetime(value_series, errors="coerce", utc=False, dayfirst=dayfirst)
    # If timestamps already contain timezone, convert to UTC. Otherwise localize using source offset.
    try:
        if getattr(dt.dt, "tz", None) is not None:
            return dt.dt.tz_convert("UTC")
    except Exception:
        pass
    offset = pd.Timedelta(hours=source_tz_offset_hours)
    return (dt - offset).dt.tz_localize("UTC", nonexistent="NaT", ambiguous="NaT")


def add_bd_time(df: pd.DataFrame, utc_col: str = "event_time_utc") -> pd.DataFrame:
    df = df.copy()
    df["event_time_bd"] = pd.to_datetime(df[utc_col], errors="coerce", utc=True) + pd.Timedelta(hours=BD_OFFSET_HOURS)
    df["business_date_bd"] = df["event_time_bd"].dt.date
    return df


def clean_key(value) -> Optional[str]:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat", "null"}:
        return None
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text.lower()


def row_keys(row: pd.Series, key_cols: Iterable[str]) -> Set[str]:
    keys: Set[str] = set()
    for col in key_cols:
        if col in row.index:
            key = clean_key(row[col])
            if key:
                keys.add(key)
    return keys


def keys_from_df(df: pd.DataFrame, key_cols: Iterable[str]) -> pd.Series:
    return df.apply(lambda r: row_keys(r, key_cols), axis=1)


def build_bp_normalized(bp_raw: pd.DataFrame) -> pd.DataFrame:
    df = clean_columns(bp_raw).copy()
    psp_name = normalize_text_series(series_or_blank(df, ["pspName", "PSP Name"]))
    mid = normalize_text_series(series_or_blank(df, ["midAlias", "MID", "mid"]))
    status = normalize_text_series(series_or_blank(df, ["status", "Status"]))
    amount = to_number(series_or_blank(df, ["amount", "Amount"]))
    currency = normalize_text_series(series_or_blank(df, ["currency", "Currency"]))

    event_time = parse_dt_utc(series_or_blank(df, ["processing_date", "completionDate", "processingDate", "created_at"]), 0)

    out = pd.DataFrame({
        "source": "BridgerPay",
        "bp_psp_name": psp_name,
        "bp_mid_alias": mid,
        "status_raw": status,
        "is_approved_bp": status.str.lower().eq("approved"),
        "amount": amount,
        "currency": currency,
        "email": series_or_blank(df, ["email", "Email"]),
        "country": series_or_blank(df, ["country", "Country", "cardCountry"]),
        "transactionId": series_or_blank(df, ["transactionId", "Transaction ID"]),
        "pspOrderId": series_or_blank(df, ["pspOrderId", "PSP Order ID"]),
        "merchantOrderId": series_or_blank(df, ["merchantOrderId", "Merchant Order ID", "Order Reference"]),
        "bp_id": series_or_blank(df, ["id", "ID"]),
        "paymentMethod": series_or_blank(df, ["paymentMethod", "Payment Method"]),
        "event_time_utc": event_time,
    })

    name_lower = out["bp_psp_name"].str.lower()
    mid_lower = out["bp_mid_alias"].str.lower()
    out["psp_code"] = "OTHER"
    out.loc[name_lower.eq("axcess"), "psp_code"] = "AX"
    out.loc[name_lower.eq("paypal"), "psp_code"] = "PayPal"
    out.loc[name_lower.eq("innatech"), "psp_code"] = "PBL"
    out.loc[name_lower.eq("paysafe"), "psp_code"] = "PS"
    out.loc[name_lower.eq("trustpayments"), "psp_code"] = "TP"
    out.loc[name_lower.eq("cardpay"), "psp_code"] = "UL"
    out.loc[name_lower.eq("zen"), "psp_code"] = "Zen"
    safe = name_lower.eq("safecharge")
    out.loc[safe & mid_lower.str.contains("eu", na=False), "psp_code"] = "N_EU"
    out.loc[safe & mid_lower.str.contains("ae|au", na=False, regex=True), "psp_code"] = "N_AU"
    out.loc[safe & out["psp_code"].eq("OTHER"), "psp_code"] = "N_AU"

    out = add_bd_time(out)
    out["match_keys"] = keys_from_df(out, ["transactionId", "pspOrderId", "merchantOrderId", "bp_id"])
    return out


def normalize_psp(code: str, raw: pd.DataFrame, tz_offset: int) -> pd.DataFrame:
    df = clean_columns(raw).copy()
    label = PSP_CONFIG[code]["label"]

    if code == "AX":
        status = normalize_text_series(series_or_blank(df, ["Result"]))
        received = status.str.upper().eq("ACK")
        event_time = parse_dt_utc(series_or_blank(df, ["RequestTimestamp"]), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "Result = ACK",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Credit", "Debit"])),
            "currency": series_or_blank(df, ["Currency"]), "email": series_or_blank(df, ["Email"]),
            "country": series_or_blank(df, ["CustomerCountry", "AccountCountry"]),
            "psp_transaction_id": series_or_blank(df, ["UniqueId", "ShortId"]),
            "psp_order_id": series_or_blank(df, ["TransactionId"]),
            "merchant_order_id": series_or_blank(df, ["InvoiceId"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code in {"N_AU", "N_EU"}:
        status = normalize_text_series(series_or_blank(df, ["Transaction Result"]))
        received = status.str.lower().eq("approved")
        event_time = parse_dt_utc(series_or_blank(df, ["Date"]), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "Transaction Result = Approved",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Amount"])),
            "currency": series_or_blank(df, ["Currency"]), "email": series_or_blank(df, ["Email Address"]),
            "country": series_or_blank(df, ["Billing Country", "Issuing Country"]),
            "psp_transaction_id": series_or_blank(df, ["Transaction ID"]),
            "psp_order_id": series_or_blank(df, ["Transaction ID"]),
            "merchant_order_id": series_or_blank(df, ["Custom Data"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "PayPal":
        status = normalize_text_series(series_or_blank(df, ["Status"]))
        amount = to_number(series_or_blank(df, ["Gross", "Net"]))
        received = status.str.lower().eq("completed") & amount.gt(0)
        date_part = normalize_text_series(series_or_blank(df, ["Date", '"Date"']))
        time_part = normalize_text_series(series_or_blank(df, ["Time"]))
        event_time = parse_dt_utc(date_part + " " + time_part, tz_offset, dayfirst=True)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "Status = Completed and Gross > 0",
            "is_received_psp": received, "amount": amount,
            "currency": series_or_blank(df, ["Currency"]), "email": series_or_blank(df, ["From Email Address"]),
            "country": series_or_blank(df, ["Country", "Country Code"]),
            "psp_transaction_id": series_or_blank(df, ["Transaction ID"]),
            "psp_order_id": series_or_blank(df, ["Transaction ID"]),
            "merchant_order_id": series_or_blank(df, ["Invoice Number", "Custom Number", "Reference Txn ID"]),
            "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "PBL":
        tx_type = normalize_text_series(series_or_blank(df, ["Tx-Type"]))
        status = normalize_text_series(series_or_blank(df, ["Status"]))
        received = tx_type.str.lower().eq("capture")
        event_time = parse_dt_utc(normalize_text_series(series_or_blank(df, ["Date"])) + " " + normalize_text_series(series_or_blank(df, ["Time"])), tz_offset, dayfirst=True)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "Tx-Type = Capture",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Amount"])),
            "currency": series_or_blank(df, ["Currency"]), "email": series_or_blank(df, ["EMail", "Email"]),
            "country": series_or_blank(df, ["Country", "IP Country"]),
            "psp_transaction_id": series_or_blank(df, ["Tx-Id", "Order No."]),
            "psp_order_id": series_or_blank(df, ["Order No."]),
            "merchant_order_id": series_or_blank(df, ["Custom 3"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "PS":
        status = normalize_text_series(series_or_blank(df, ["Status"]))
        tx_type = normalize_text_series(series_or_blank(df, ["Transaction Type"]))
        currency = normalize_text_series(series_or_blank(df, ["Currency"]))
        received = status.str.lower().eq("completed") & tx_type.str.lower().eq("authorization") & currency.str.upper().eq("USD")
        event_time = parse_dt_utc(normalize_text_series(series_or_blank(df, ["Transaction Date"])) + " " + normalize_text_series(series_or_blank(df, ["Transaction Time (GMT)"])), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "USD + authorization + Completed",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Amount"])),
            "currency": currency, "email": pd.Series([pd.NA] * len(df), index=df.index),
            "country": pd.Series([pd.NA] * len(df), index=df.index),
            "psp_transaction_id": series_or_blank(df, ["Transaction ID"]),
            "psp_order_id": series_or_blank(df, ["Transaction ID"]),
            "merchant_order_id": series_or_blank(df, ["Merchant Transaction ID"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "TP":
        settle_status = normalize_text_series(series_or_blank(df, ["Settle Status"]))
        received = settle_status.eq("100")
        event_time = parse_dt_utc(series_or_blank(df, ["Timestamp (GMT)"]), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": settle_status, "received_rule": "Settle Status = 100",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Settle Amount", "Authorised Amount"])),
            "currency": series_or_blank(df, ["Currency"]), "email": pd.Series([pd.NA] * len(df), index=df.index),
            "country": pd.Series([pd.NA] * len(df), index=df.index),
            "psp_transaction_id": series_or_blank(df, ["Reference"]),
            "psp_order_id": series_or_blank(df, ["Reference"]),
            "merchant_order_id": series_or_blank(df, ["Order Reference"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "Zen":
        channel = normalize_text_series(series_or_blank(df, ["payment_channel"])).str.lower()
        method = normalize_text_series(series_or_blank(df, ["payment_method"])).str.lower()
        tx_type = normalize_text_series(series_or_blank(df, ["transaction_type"]))
        accepted = normalize_text_series(series_or_blank(df, ["accepted_at"])).ne("")
        received = method.eq("card") & ~channel.isin(["apple pay", "google pay"]) & accepted
        event_time = parse_dt_utc(series_or_blank(df, ["accepted_at", "created_at"]), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": tx_type, "received_rule": "Card only, excluding Apple Pay/Google Pay, accepted_at not blank",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["transaction_amount", "authorization_amount"])),
            "currency": series_or_blank(df, ["transaction_currency", "authorization_currency"]), "email": pd.Series([pd.NA] * len(df), index=df.index),
            "country": series_or_blank(df, ["customer_country", "card_country"]),
            "psp_transaction_id": series_or_blank(df, ["transaction_id"]),
            "psp_order_id": series_or_blank(df, ["transaction_id"]),
            "merchant_order_id": series_or_blank(df, ["merchant_transaction_id"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    elif code == "UL":
        status = normalize_text_series(series_or_blank(df, ["Status"]))
        received = status.str.lower().isin(["captured", "capture", "captures"])
        event_time = parse_dt_utc(series_or_blank(df, ["Payment date"]), tz_offset)
        out = pd.DataFrame({
            "psp_code": code, "source": label, "status_raw": status, "received_rule": "Status = Captured",
            "is_received_psp": received, "amount": to_number(series_or_blank(df, ["Amount"])),
            "currency": series_or_blank(df, ["CUR", "Currency"]), "email": series_or_blank(df, ["Email"]),
            "country": series_or_blank(df, ["Card country", "IP country"]),
            "psp_transaction_id": series_or_blank(df, ["Payment ID"]),
            "psp_order_id": series_or_blank(df, ["Payment ID"]),
            "merchant_order_id": series_or_blank(df, ["Statement ID"]), "event_time_utc": event_time,
        })
        key_cols = ["psp_transaction_id", "psp_order_id", "merchant_order_id"]

    else:
        raise ValueError(f"Unsupported PSP code: {code}")

    out = add_bd_time(out)
    out["match_keys"] = keys_from_df(out, key_cols)
    return out


def filter_by_date(df: pd.DataFrame, start_d: Optional[date], end_d: Optional[date]) -> pd.DataFrame:
    if df.empty or "business_date_bd" not in df.columns or start_d is None or end_d is None:
        return df
    mask = df["business_date_bd"].isna() | ((df["business_date_bd"] >= start_d) & (df["business_date_bd"] <= end_d))
    return df.loc[mask].copy()


def build_key_map(df: pd.DataFrame) -> Dict[str, List[int]]:
    key_map: Dict[str, List[int]] = {}
    for idx, keys in df["match_keys"].items():
        for key in keys:
            key_map.setdefault(key, []).append(idx)
    return key_map


def matched_indices(keys: Set[str], key_map: Dict[str, List[int]]) -> List[int]:
    found: List[int] = []
    for key in keys:
        found.extend(key_map.get(key, []))
    return sorted(set(found))


def summarize_matches(matched_bp: pd.DataFrame) -> Tuple[str, str, str]:
    if matched_bp.empty:
        return "", "", ""
    statuses = ", ".join(sorted(set(normalize_text_series(matched_bp["status_raw"]).tolist())))
    bp_ids = ", ".join(normalize_text_series(matched_bp["bp_id"]).dropna().astype(str).head(5).tolist())
    order_ids = ", ".join(normalize_text_series(matched_bp["merchantOrderId"]).dropna().astype(str).head(5).tolist())
    return statuses, bp_ids, order_ids


def reconcile(bp: pd.DataFrame, psp: pd.DataFrame, selected_codes: List[str]) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    psp_received = psp[psp["is_received_psp"]].copy()
    bp_relevant = bp[bp["psp_code"].isin(selected_codes)].copy()

    psp_to_bp_rows = []
    bp_to_psp_rows = []
    summary_rows = []

    for code in selected_codes:
        psp_code_df = psp_received[psp_received["psp_code"].eq(code)].copy()
        bp_code_df = bp_relevant[bp_relevant["psp_code"].eq(code)].copy()
        bp_map = build_key_map(bp_code_df)
        psp_map = build_key_map(psp_code_df)

        psp_received_count = len(psp_code_df)
        psp_received_amount = psp_code_df["amount"].sum(min_count=1)
        bp_approved_df = bp_code_df[bp_code_df["is_approved_bp"]].copy()
        bp_approved_count = len(bp_approved_df)
        bp_approved_amount = bp_approved_df["amount"].sum(min_count=1)

        psp_issue_count = 0
        bp_issue_count = 0
        psp_issue_amount = 0.0
        bp_issue_amount = 0.0

        for idx, row in psp_code_df.iterrows():
            indices = matched_indices(row["match_keys"], bp_map)
            matched_bp = bp_code_df.loc[indices] if indices else pd.DataFrame()
            has_approved = (not matched_bp.empty) and matched_bp["is_approved_bp"].any()
            if not has_approved:
                statuses, bp_ids, order_ids = summarize_matches(matched_bp)
                item = row.drop(labels=["match_keys"]).to_dict()
                item.update({
                    "issue_type": "PSP received but BP not approved",
                    "matched_bp_statuses": statuses or "No BP match",
                    "matched_bp_ids": bp_ids,
                    "matched_bp_merchant_orders": order_ids,
                })
                psp_to_bp_rows.append(item)
                psp_issue_count += 1
                if pd.notna(row.get("amount")):
                    psp_issue_amount += float(row.get("amount", 0) or 0)

        for idx, row in bp_approved_df.iterrows():
            indices = matched_indices(row["match_keys"], psp_map)
            if not indices:
                item = row.drop(labels=["match_keys"]).to_dict()
                item.update({
                    "issue_type": "BP approved but PSP not received",
                    "received_rule_checked": PSP_CONFIG[code]["label"],
                })
                bp_to_psp_rows.append(item)
                bp_issue_count += 1
                if pd.notna(row.get("amount")):
                    bp_issue_amount += float(row.get("amount", 0) or 0)

        summary_rows.append({
            "PSP": code,
            "PSP Label": PSP_CONFIG[code]["label"],
            "PSP Received Count": psp_received_count,
            "PSP Received Amount": psp_received_amount,
            "BP Approved Count": bp_approved_count,
            "BP Approved Amount": bp_approved_amount,
            "PSP received but BP not approved Count": psp_issue_count,
            "PSP received but BP not approved Amount": psp_issue_amount,
            "BP approved but PSP not received Count": bp_issue_count,
            "BP approved but PSP not received Amount": bp_issue_amount,
        })

    return pd.DataFrame(summary_rows), pd.DataFrame(psp_to_bp_rows), pd.DataFrame(bp_to_psp_rows)


def export_excel(summary: pd.DataFrame, psp_to_bp: pd.DataFrame, bp_to_psp: pd.DataFrame) -> bytes:
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        summary.to_excel(writer, sheet_name="Summary", index=False)
        psp_to_bp.to_excel(writer, sheet_name="PSP_received_BP_not_approved", index=False)
        bp_to_psp.to_excel(writer, sheet_name="BP_approved_PSP_missing", index=False)
        workbook = writer.book
        header_fmt = workbook.add_format({"bold": True, "bg_color": "#D9EAF7", "border": 1})
        money_fmt = workbook.add_format({"num_format": "#,##0.00"})
        date_fmt = workbook.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
        for sheet_name, data in {
            "Summary": summary,
            "PSP_received_BP_not_approved": psp_to_bp,
            "BP_approved_PSP_missing": bp_to_psp,
        }.items():
            ws = writer.sheets[sheet_name]
            for col_num, value in enumerate(data.columns):
                ws.write(0, col_num, value, header_fmt)
                width = min(max(len(str(value)) + 2, 12), 38)
                ws.set_column(col_num, col_num, width)
            for col_num, col_name in enumerate(data.columns):
                low = str(col_name).lower()
                if "amount" in low:
                    ws.set_column(col_num, col_num, 16, money_fmt)
                if "time" in low or "date" in low:
                    ws.set_column(col_num, col_num, 22, date_fmt)
            ws.autofilter(0, 0, max(len(data), 1), max(len(data.columns) - 1, 0))
            ws.freeze_panes(1, 0)
    return output.getvalue()


st.set_page_config(page_title="PSP ↔ BridgerPay Reconciliation", page_icon="🔁", layout="wide")
st.title("PSP ↔ BridgerPay Reconciliation Tool")
st.caption("Find payments received in PSP but not approved in BridgerPay, and BridgerPay approved payments missing in PSP received reports.")

with st.sidebar:
    st.header("1. Upload reports")
    bp_file = st.file_uploader("BridgerPay report", type=["csv"], key="bp")
    st.markdown("**PSP reports**")
    uploaded_psp = {}
    for code, cfg in PSP_CONFIG.items():
        uploaded_psp[code] = st.file_uploader(f"{code} — {cfg['label']}", type=["csv", "xlsx", "xls"], key=f"psp_{code}")

    st.header("2. Timezone settings")
    st.caption("Default values are set from your provided rules. Change only if a provider changes report timezone.")
    tz_offsets = {}
    for code, cfg in PSP_CONFIG.items():
        if uploaded_psp.get(code) is not None:
            tz_offsets[code] = st.number_input(f"{code} source GMT offset", value=int(cfg["default_tz"]), step=1, key=f"tz_{code}")

if not bp_file:
    st.info("Upload the BridgerPay report and at least one PSP report to start.")
    st.stop()

if True:
    try:
        bp_raw = read_uploaded(bp_file)
        bp_norm = build_bp_normalized(bp_raw)

        psp_frames = []
        selected_codes = []
        for code, file in uploaded_psp.items():
            if file is not None:
                selected_codes.append(code)
                raw = read_uploaded(file, code)
                psp_frames.append(normalize_psp(code, raw, int(tz_offsets.get(code, PSP_CONFIG[code]["default_tz"]))))

        if not psp_frames:
            st.warning("Please upload at least one PSP report.")
            st.stop()

        psp_norm = pd.concat(psp_frames, ignore_index=True)

        min_date = min(
            [d for d in pd.concat([bp_norm["business_date_bd"], psp_norm["business_date_bd"]]).dropna().tolist()],
            default=None,
        )
        max_date = max(
            [d for d in pd.concat([bp_norm["business_date_bd"], psp_norm["business_date_bd"]]).dropna().tolist()],
            default=None,
        )

        st.subheader("Date filter — GMT+6 business date")
        col1, col2 = st.columns(2)
        with col1:
            start_d = st.date_input("Start date", value=min_date or date.today())
        with col2:
            end_d = st.date_input("End date", value=max_date or date.today())

        bp_filtered = filter_by_date(bp_norm, start_d, end_d)
        psp_filtered = filter_by_date(psp_norm, start_d, end_d)

        summary, psp_to_bp, bp_to_psp = reconcile(bp_filtered, psp_filtered, selected_codes)

        total_psp_issue = int(summary["PSP received but BP not approved Count"].sum()) if not summary.empty else 0
        total_bp_issue = int(summary["BP approved but PSP not received Count"].sum()) if not summary.empty else 0
        total_psp_amt = float(summary["PSP received but BP not approved Amount"].sum()) if not summary.empty else 0.0
        total_bp_amt = float(summary["BP approved but PSP not received Amount"].sum()) if not summary.empty else 0.0

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("PSP received, BP not approved", f"{total_psp_issue:,}")
        k2.metric("Amount", f"${total_psp_amt:,.2f}")
        k3.metric("BP approved, PSP missing", f"{total_bp_issue:,}")
        k4.metric("Amount", f"${total_bp_amt:,.2f}")

        st.subheader("Summary by PSP")
        st.dataframe(summary, use_container_width=True, hide_index=True)

        tab1, tab2, tab3 = st.tabs([
            "PSP received but BP not approved",
            "BP approved but PSP not received",
            "Normalized data preview",
        ])
        with tab1:
            st.dataframe(psp_to_bp, use_container_width=True, hide_index=True)
        with tab2:
            st.dataframe(bp_to_psp, use_container_width=True, hide_index=True)
        with tab3:
            c1, c2 = st.columns(2)
            with c1:
                st.write("BridgerPay normalized")
                st.dataframe(bp_filtered.drop(columns=["match_keys"], errors="ignore").head(500), use_container_width=True, hide_index=True)
            with c2:
                st.write("PSP normalized")
                st.dataframe(psp_filtered.drop(columns=["match_keys"], errors="ignore").head(500), use_container_width=True, hide_index=True)

        excel_bytes = export_excel(summary, psp_to_bp, bp_to_psp)
        st.download_button(
            "Download reconciliation Excel",
            data=excel_bytes,
            file_name="psp_bridgerpay_reconciliation.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    except Exception as exc:
        st.error(f"Reconciliation failed: {exc}")
        st.exception(exc)
