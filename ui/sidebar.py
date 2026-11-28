"""Sidebar: branding, upload, dataset summary, preview, data quality, reset."""
from __future__ import annotations

import streamlit as st

from config import PROJECT_ROOT
from core.data_loader import DatasetValidationError
from core.session_manager import AppSession, reset_session

SAMPLE_PATH = PROJECT_ROOT / "sample_data" / "sales_2026.csv"
_UPLOADER_GEN = "_dp_uploader_gen"   # bump to clear the file_uploader widget
_LAST_UPLOAD = "_dp_last_upload_id"
_FLASH = "_dp_flash"
DEMO_FAULT_KEY = "demo_fault_injection"


def _ingest(session: AppSession, data: bytes, name: str) -> None:
    try:
        ds = session.load_dataset(data, name)
        st.session_state[_FLASH] = ("success", f"Loaded **{ds.filename}**: {ds.n_rows:,} rows × {ds.n_cols} columns")
    except DatasetValidationError as exc:
        st.session_state[_FLASH] = ("error", str(exc))


def render_sidebar(session: AppSession, *, busy: bool = False) -> None:
    gen = st.session_state.setdefault(_UPLOADER_GEN, 0)
    with st.sidebar:
        st.markdown('<div class="dp-brand">Data<span>Pilot</span></div>'
                    '<div class="dp-tag">Self-correcting AI data analyst</div>', unsafe_allow_html=True)
        st.divider()

        up = st.file_uploader(
            "Upload a sales CSV", type=["csv"], key=f"uploader_{gen}",
            help=f"CSV with a header row. Max {session.settings.max_upload_size_mb} MB.",
            disabled=busy,
        )
        if busy:
            st.caption("⏳ An analysis is running - the dataset cannot be changed until it finishes.")
        if up is not None and not busy and st.session_state.get(_LAST_UPLOAD) != up.file_id:
            st.session_state[_LAST_UPLOAD] = up.file_id
            _ingest(session, up.getvalue(), up.name)

        if not session.has_dataset and SAMPLE_PATH.exists():
            if st.button("Use sample sales dataset", width="stretch", key="use_sample", disabled=busy):
                _ingest(session, SAMPLE_PATH.read_bytes(), SAMPLE_PATH.name)
                st.rerun()

        flash = st.session_state.pop(_FLASH, None)
        if flash:
            (st.success if flash[0] == "success" else st.error)(flash[1])

        if session.has_dataset:
            ds, prof = session.dataset, session.profile
            st.markdown(f"**📄 {ds.filename}**")
            c1, c2 = st.columns(2)
            c1.metric("Rows", f"{ds.n_rows:,}")
            c2.metric("Columns", ds.n_cols)
            for w in ds.warnings:
                st.caption(f"⚠️ {w}")

            with st.expander("Dataset preview", expanded=False):
                st.dataframe(ds.df.head(100), height=260, hide_index=True)

            with st.expander("Data quality summary", expanded=True):
                # One line instead of two narrow metric tiles (tiles truncate in the sidebar).
                st.markdown(f"**{prof.total_missing:,}** missing cells · **{prof.n_duplicate_rows:,}** duplicate rows")
                roles = {
                    "Date": prof.date_columns, "Numeric": prof.numeric_columns,
                    "Categorical": prof.categorical_columns,
                }
                for label, cols in roles.items():
                    st.caption(f"**{label}:** {', '.join(cols) if cols else '—'}")
                if prof.issues:
                    icon = {"error": "🛑", "warning": "⚠️", "info": "ℹ️"}
                    for issue in prof.issues:
                        st.caption(f"{icon[issue.severity]} {issue.message}")
                else:
                    st.caption("✅ No data-quality issues detected.")

        with st.expander("Demo options", expanded=False):
            st.toggle("Inject a deliberate bug into the first execution", key=DEMO_FAULT_KEY,
                      help="Demonstrates self-correction: the Executor plants one wrong column name in the "
                           "first attempt; the script really fails and the Coder must fix it. Clearly marked "
                           "in the agent log.")
        st.divider()
        if st.button("🔄 Reset session", width="stretch", key="reset_session",
                     help="Clears the dataset, all analyses and generated files for this session."):
            reset_session(st.session_state, session.settings)
            st.session_state[_UPLOADER_GEN] = gen + 1
            st.session_state.pop(_LAST_UPLOAD, None)
            st.rerun()
