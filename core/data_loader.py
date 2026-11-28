"""Safe CSV ingestion.

`load_csv()` takes the raw uploaded bytes (never a user-controlled path) and
either returns a `LoadedDataset` or raises `DatasetValidationError` with a
message suitable for showing to a non-technical user.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

import pandas as pd

from config import Settings, get_settings
from utils.helpers import safe_filename, sha256_bytes
from utils.logging_config import get_logger

log = get_logger(__name__)

ALLOWED_EXTENSIONS = (".csv", ".txt")
CANDIDATE_DELIMITERS = ",;\t|"
ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
MAX_COLUMNS = 500
MAX_COLUMN_NAME_LEN = 80
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


class DatasetValidationError(ValueError):
    """Raised when an upload cannot be used. The message is user-facing."""


@dataclass
class LoadedDataset:
    df: pd.DataFrame
    filename: str
    sha256: str
    size_bytes: int
    encoding: str
    delimiter: str
    warnings: list[str] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.df)

    @property
    def n_cols(self) -> int:
        return self.df.shape[1]


def _decode(data: bytes) -> tuple[str, str]:
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    # latin-1 decodes any byte sequence, so this is unreachable in practice.
    raise DatasetValidationError("The file's text encoding could not be read. Save it as UTF-8 CSV.")


def _sniff_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:50])
    try:
        return csv.Sniffer().sniff(sample, delimiters=CANDIDATE_DELIMITERS).delimiter
    except csv.Error:
        # Single-column files or unusual quoting: fall back to the most frequent candidate.
        first = text.splitlines()[0] if text else ""
        counts = {d: first.count(d) for d in CANDIDATE_DELIMITERS}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else ","


def _header_fields(text: str, delimiter: str) -> list[str]:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    for row in reader:
        return [c.strip() for c in row]
    return []


def load_csv(data: bytes, filename: str, settings: Settings | None = None) -> LoadedDataset:
    settings = settings or get_settings()
    name = safe_filename(filename)

    if not name.lower().endswith(ALLOWED_EXTENSIONS):
        raise DatasetValidationError(f"'{name}' is not a CSV file. Please upload a .csv file.")
    if len(data) == 0:
        raise DatasetValidationError("The uploaded file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise DatasetValidationError(
            f"The file is {len(data) / 1_048_576:.1f} MB; the limit is {settings.max_upload_size_mb} MB."
        )
    if b"\x00" in data[:8192]:
        raise DatasetValidationError(
            "This looks like a binary file (e.g. Excel .xlsx), not CSV text. Export it as CSV first."
        )

    text, encoding = _decode(data)
    if not text.strip():
        raise DatasetValidationError("The uploaded file contains no data.")
    delimiter = _sniff_delimiter(text)

    header = _header_fields(text, delimiter)
    if not header or all(h == "" for h in header):
        raise DatasetValidationError("The file has no header row with column names.")
    too_long = [h[:30] + "..." for h in header if len(h) > MAX_COLUMN_NAME_LEN]
    if too_long:
        raise DatasetValidationError(
            f"Column names must be at most {MAX_COLUMN_NAME_LEN} characters (found: {', '.join(too_long[:3])}).")
    if any(_CONTROL_CHARS.search(h) for h in header):
        raise DatasetValidationError("Column names contain hidden control characters. Clean the header row and re-upload.")
    dupes = sorted({h for h in header if h and header.count(h) > 1})
    if dupes:
        raise DatasetValidationError(f"Duplicate column names found: {', '.join(dupes)}. Rename them and re-upload.")
    if len(header) > MAX_COLUMNS:
        raise DatasetValidationError(f"The file has {len(header)} columns; the limit is {MAX_COLUMNS}.")

    try:
        df = pd.read_csv(
            io.StringIO(text),
            sep=delimiter,
            skipinitialspace=True,
            on_bad_lines="error",
            nrows=settings.max_upload_rows + 1,
        )
    except pd.errors.EmptyDataError as exc:
        raise DatasetValidationError("The file contains no data.") from exc
    except pd.errors.ParserError as exc:
        raise DatasetValidationError(f"The CSV is malformed and could not be parsed: {exc}") from exc

    if len(df) > settings.max_upload_rows:
        raise DatasetValidationError(f"The file has more than {settings.max_upload_rows:,} rows.")
    if df.empty:
        raise DatasetValidationError("The file has column headers but no data rows.")

    df.columns = [str(c).strip() for c in df.columns]
    warnings: list[str] = []
    unnamed = [c for c in df.columns if c.startswith("Unnamed:")]
    if unnamed:
        warnings.append(f"{len(unnamed)} column(s) have no header name ({', '.join(unnamed)}).")
    if delimiter != ",":
        warnings.append(f"Detected delimiter {delimiter!r} instead of comma.")

    log.info("Loaded %s: %d rows x %d cols (enc=%s, sep=%r)", name, len(df), df.shape[1], encoding, delimiter)
    return LoadedDataset(
        df=df, filename=name, sha256=sha256_bytes(data), size_bytes=len(data),
        encoding=encoding, delimiter=delimiter, warnings=warnings,
    )
