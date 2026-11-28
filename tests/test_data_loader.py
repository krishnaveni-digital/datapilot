"""Phase 2: CSV validation, profiling, data quality, date parsing, revenue."""
import numpy as np
import pandas as pd
import pytest

from config import Settings
from core.data_loader import DatasetValidationError, load_csv
from core.data_profiler import (
    compute_revenue, detect_date_format, detect_discount_format,
    detect_sales_schema, profile_dataframe,
)


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, output_dir=tmp_path, max_upload_size_mb=1, max_upload_rows=1000)


def _csv(text: str) -> bytes:
    return text.strip().encode("utf-8") + b"\n"


SALES = """
order_date,region,category,product,units,unit_price,discount
2026-08-03,West,Electronics,Laptop,2,1000,0.10
2026-08-04,East,Furniture,Chair,1,200,0
2026-09-01,West,Electronics,Laptop,1,1000,
2026-09-02,North,Apparel,Jacket,4,50,0.25
"""


# ------------------------------------------------------------------ 1. valid upload
def test_valid_csv_upload(sample_csv_path):
    ds = load_csv(sample_csv_path.read_bytes(), "sales_2026.csv")
    assert ds.n_rows == 6010 and ds.n_cols == 7
    assert ds.delimiter == "," and ds.encoding == "utf-8-sig"
    assert len(ds.sha256) == 64


def test_semicolon_and_bom_and_cp1252(settings):
    data = "\ufeffcity;sales\nMünchen;10\nKöln;20\n".encode("utf-8")
    ds = load_csv(data, "x.csv", settings)
    assert list(ds.df.columns) == ["city", "sales"] and ds.delimiter == ";"
    latin = "city,sales\nMünchen,10\n".encode("cp1252")
    assert load_csv(latin, "y.csv", settings).df.loc[0, "city"] == "München"


# ------------------------------------------------------------------ 2. invalid uploads
@pytest.mark.parametrize("data,name,msg", [
    (b"a,b\n1,2\n", "report.xlsx", "not a CSV"),
    (b"PK\x03\x04\x00\x00binary", "data.csv", "binary"),
    (b'a,b\n1,2\n3,4,5,6\n', "bad.csv", "malformed"),
    (b"a,a\n1,2\n", "dup.csv", "Duplicate column"),
])
def test_invalid_csv_rejected(settings, data, name, msg):
    with pytest.raises(DatasetValidationError, match=msg):
        load_csv(data, name, settings)


def test_size_limit(settings):
    big = b"a,b\n" + b"1,2\n" * 300_000  # > 1 MB
    with pytest.raises(DatasetValidationError, match="limit is 1 MB"):
        load_csv(big, "big.csv", settings)


def test_row_limit(settings):
    rows = b"a\n" + b"1\n" * 1001
    with pytest.raises(DatasetValidationError, match="more than 1,000 rows"):
        load_csv(rows, "rows.csv", settings)


def test_path_traversal_filename_sanitised(settings):
    ds = load_csv(b"a\n1\n", "../../etc/evil.csv", settings)
    assert ds.filename == "evil.csv"


# ------------------------------------------------------------------ 3. empty dataset
@pytest.mark.parametrize("data", [b"", b"   \n\n", b"a,b,c\n"])
def test_empty_dataset_rejected(settings, data):
    with pytest.raises(DatasetValidationError, match="empty|no data"):
        load_csv(data, "empty.csv", settings)


# ------------------------------------------------------------------ 4. missing columns
def test_missing_sales_columns_require_clarification():
    df = pd.DataFrame({"order_date": ["2026-01-01"], "region": ["West"], "discount": [0.1]})
    schema = detect_sales_schema(df)
    assert not schema.revenue_computable
    assert {"units", "unit_price"} <= set(schema.missing_fields)
    assert any("quantity" in q for q in schema.clarification_needed)
    with pytest.raises(ValueError, match="not computable"):
        compute_revenue(df, schema)


def test_non_sales_dataset_has_no_schema():
    df = pd.DataFrame({"patient": ["a", "b"], "age": [30, 40]})
    assert detect_sales_schema(df) is None
    assert profile_dataframe(df).sales_schema is None


def test_synonym_mapping():
    df = pd.DataFrame({"Date": ["2026-01-01"], "Qty": [2], "Unit-Price ($)": [10.0], "Discount %": [10]})
    s = detect_sales_schema(df)
    assert s.mapping["units"] == "Qty" and s.mapping["unit_price"] == "Unit-Price ($)"
    assert s.mapping["order_date"] == "Date"
    # A discount column must never be silently ignored.
    assert s.mapping["discount"] == "Discount %" and s.discount_format == "percent"
    assert compute_revenue(df, s).tolist() == pytest.approx([18.0])


# ------------------------------------------------------------------ 5/6. missing values & duplicates
def test_missing_values_and_duplicates_reported(settings):
    ds = load_csv(_csv(SALES + "\n2026-09-02,North,Apparel,Jacket,4,50,0.25"), "s.csv", settings)
    p = profile_dataframe(ds.df, ds.filename)
    by = {c.name: c for c in p.columns}
    assert by["discount"].n_missing == 1
    assert p.n_duplicate_rows == 1
    assert any("duplicate" in i.message for i in p.issues)
    assert any("missing" in i.message and i.column == "discount" for i in p.issues)
    assert p.sales_schema.discount_missing == 1


def test_sample_dataset_quality(sample_csv_path):
    ds = load_csv(sample_csv_path.read_bytes(), "sales_2026.csv")
    p = profile_dataframe(ds.df, ds.filename)
    assert p.n_duplicate_rows == 10
    assert p.total_missing == 12
    assert p.date_columns == ["order_date"]
    assert set(p.numeric_columns) == {"units", "unit_price", "discount"}
    assert set(p.categorical_columns) == {"region", "category", "product"}


# ------------------------------------------------------------------ 7. date parsing
@pytest.mark.parametrize("values,fmt,ambiguous", [
    (["2026-01-31", "2026-02-01"], "%Y-%m-%d", False),
    (["31/01/2026", "15/02/2026"], "%d/%m/%Y", False),
    (["01/31/2026", "02/15/2026"], "%m/%d/%Y", False),
    (["01/02/2026", "03/04/2026"], "%d/%m/%Y", True),  # day/month cannot be inferred
    (["2026-01-31T10:00:00", "2026-02-01T11:30:00"], "%Y-%m-%dT%H:%M:%S", False),
])
def test_date_format_detection(values, fmt, ambiguous):
    got_fmt, rate, amb = detect_date_format(pd.Series(values, dtype="str"))
    assert got_fmt == fmt and rate == 1.0 and amb is ambiguous


def test_ambiguous_dates_flagged_in_profile():
    df = pd.DataFrame({"order_date": ["01/02/2026", "03/04/2026", "05/06/2026"]})
    p = profile_dataframe(df)
    assert p.columns[0].role == "datetime" and p.columns[0].date_ambiguous
    assert any("ambiguous" in i.message for i in p.issues)


def test_non_date_text_not_detected_as_date():
    df = pd.DataFrame({"sku": ["A-100", "B-200", "C-300"], "notes": ["hello", "world", "x"]})
    p = profile_dataframe(df)
    assert all(c.role != "datetime" for c in p.columns)


def test_numeric_text_detected():
    df = pd.DataFrame({"price": ["$1,200.50", "$99.00", "$5.25"]})
    p = profile_dataframe(df)
    assert p.columns[0].role == "numeric_text"
    assert p.columns[0].max == 1200.5


# ------------------------------------------------------------------ 8. revenue calculation
def test_revenue_fraction_discount(settings):
    ds = load_csv(_csv(SALES), "s.csv", settings)
    schema = profile_dataframe(ds.df).sales_schema
    assert schema.discount_format == "fraction"
    rev = compute_revenue(ds.df, schema)  # missing discount -> 0
    assert rev.tolist() == pytest.approx([1800.0, 200.0, 1000.0, 150.0])
    dropped = compute_revenue(ds.df, schema, missing_discount="drop")
    assert np.isnan(dropped.iloc[2])


def test_revenue_percent_discount_normalised():
    df = pd.DataFrame({"units": [2, 1], "unit_price": [100.0, 50.0], "discount": [10, 25]})
    s = detect_sales_schema(df)
    assert s.discount_format == "percent"
    assert compute_revenue(df, s).tolist() == pytest.approx([180.0, 37.5])
    assert "/ 100" in s.revenue_rule()


def test_revenue_percent_string_discount():
    df = pd.DataFrame({"units": [2, 1, 1], "unit_price": [100.0, 50.0, 10.0],
                       "discount": ["10%", "25%", None]})
    s = detect_sales_schema(df)
    assert s.discount_format == "percent_string"
    assert compute_revenue(df, s).tolist() == pytest.approx([180.0, 37.5, 10.0])


@pytest.mark.parametrize("values,expected", [
    ([0.0, 0.1, 0.35], "fraction"),
    ([0, 5, 50], "percent"),
    ([0, 1, 1, 0], "ambiguous"),
    ([-0.1, 0.2], "invalid"),
    ([0, 150], "invalid"),
])
def test_discount_format_detection(values, expected):
    assert detect_discount_format(pd.Series(values)) == expected


def test_ambiguous_discount_blocks_revenue():
    df = pd.DataFrame({"units": [1, 2], "unit_price": [10.0, 20.0], "discount": [0, 1]})
    s = detect_sales_schema(df)
    assert not s.revenue_computable and s.clarification_needed


def test_revenue_column_used_when_no_units():
    df = pd.DataFrame({"date": ["2026-01-01"], "region": ["W"], "sales": [123.4]})
    s = detect_sales_schema(df)
    assert s.revenue_source == "column"
    assert compute_revenue(df, s).tolist() == [123.4]


def test_revenue_matches_independent_calc_on_sample(sample_csv_path):
    df = pd.read_csv(sample_csv_path)
    s = detect_sales_schema(df)
    expected = (df.units * df.unit_price * (1 - df.discount.fillna(0))).sum()
    assert compute_revenue(df, s).sum() == pytest.approx(expected)


# ------------------------------------------------------------------ prompt summary
def test_prompt_text_contains_schema_but_is_compact(sample_csv_path):
    df = pd.read_csv(sample_csv_path)
    text = profile_dataframe(df, "sales_2026.csv").to_prompt_text()
    for col in df.columns:
        assert col in text
    assert "REVENUE RULE" in text and "decimal fraction" in text
    assert len(text) < 4000  # keeps per-call token cost low


def test_profile_is_serialisable(sample_csv_path):
    import json
    p = profile_dataframe(pd.read_csv(sample_csv_path))
    json.dumps(p.to_dict())
