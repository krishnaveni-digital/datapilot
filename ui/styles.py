"""Global CSS. Only static styles live here - never interpolate user content into it.

Design language: navy ink, warm ivory surfaces, restrained champagne-gold accent, Source Serif 4 headings
and figures, Inter for interface text (fonts are self-hosted, see .streamlit/config.toml).
"""

CSS = """
<style>
:root {
  --dp-ink: #13294B; --dp-text: #1B2433; --dp-muted: #6B7280; --dp-line: #E4DCCD; --dp-card: #FFFFFF;
  --dp-ivory: #FAF8F4; --dp-gold: #B8924A; --dp-gold-ink: #8A6A2F; --dp-gold-soft: #F6EFE1;
  --dp-brand: #13294B; --dp-brand-soft: #EEF1F7;
  --dp-ok: #2F6B4F; --dp-ok-soft: #E7F1EC; --dp-warn: #9A6A1B; --dp-warn-soft: #FBF1DE;
  --dp-bad: #A23B3B; --dp-bad-soft: #F8E7E7; --dp-idle: #9AA3AF; --dp-idle-soft: #F3F0EA;
  --dp-shadow: 0 1px 2px rgba(19, 41, 75, .05), 0 10px 28px -16px rgba(19, 41, 75, .22);
  --dp-serif: "SourceSerif4", Georgia, "Times New Roman", serif;
}

/* ---------- layout ---------- */
.block-container { padding-top: 2.6rem; max-width: 1180px; }
h1, h2, h3, h4 { letter-spacing: -0.01em; color: var(--dp-ink); }

/* ---------- hero ---------- */
.dp-eyebrow { font-size: .74rem; font-weight: 600; letter-spacing: .16em; text-transform: uppercase;
              color: var(--dp-gold-ink); margin-bottom: .55rem; }
.dp-hero h1 { font-family: var(--dp-serif); font-size: 2.65rem; font-weight: 650; line-height: 1.1;
              letter-spacing: -0.02em; margin: 0 0 .6rem 0; color: var(--dp-ink); padding: 0; }
.dp-hero p  { color: var(--dp-muted); font-size: 1.06rem; line-height: 1.6; margin: 0; max-width: 46rem; }
hr.dp-rule { width: 56px; height: 2px !important; background-color: var(--dp-gold) !important; border: none !important;
             opacity: 1; margin: 1.35rem 0 1.7rem 0 !important; }

/* ---------- sidebar brand (dark navy sidebar) ---------- */
.dp-brand { font-family: var(--dp-serif); font-weight: 650; font-size: 1.55rem; letter-spacing: -0.01em;
            color: var(--dp-ink); }
.dp-brand span { color: var(--dp-gold); }
.dp-tag { color: var(--dp-muted); font-size: .78rem; letter-spacing: .08em; text-transform: uppercase;
          margin-top: .1rem; }
section[data-testid="stSidebar"] .dp-brand { color: #F7F2E8; }
section[data-testid="stSidebar"] .dp-brand span { color: #D4B26A; }
section[data-testid="stSidebar"] .dp-tag { color: #B9B3A6; }
section[data-testid="stSidebar"] hr { border-color: rgba(212, 178, 106, .25); }

/* ---------- cards ---------- */
.dp-card { background: var(--dp-card); border: 1px solid var(--dp-line); border-radius: 14px;
           padding: 1.25rem 1.25rem 1.3rem; height: 100%; box-shadow: var(--dp-shadow);
           transition: transform .18s ease, box-shadow .18s ease, border-color .18s ease; }
.dp-card:hover { transform: translateY(-2px); border-color: #D9C9A6;
                 box-shadow: 0 1px 2px rgba(19,41,75,.06), 0 16px 34px -18px rgba(19,41,75,.32); }
.dp-card h4 { font-family: var(--dp-serif); margin: .35rem 0 .45rem 0; font-size: 1.12rem; font-weight: 600;
              color: var(--dp-ink); padding: 0; }
.dp-card p  { margin: 0; color: var(--dp-muted); font-size: .9rem; line-height: 1.55; }
.dp-card .dp-icon { font-size: 1.3rem; }
.dp-card.dp-step-card  { min-height: 12.6rem; }
.dp-card.dp-agent-card { min-height: 14.6rem; }
.dp-num  { font-family: var(--dp-serif); font-size: 1.9rem; font-weight: 600; color: var(--dp-gold);
           line-height: 1; }
.dp-role { font-size: .68rem; font-weight: 600; letter-spacing: .14em; text-transform: uppercase;
           color: var(--dp-gold-ink); }
.dp-section { font-family: var(--dp-serif); font-size: 1.3rem; font-weight: 600; color: var(--dp-ink);
              margin: 1.9rem 0 .9rem 0; }

/* ---------- metric tiles ---------- */
div[data-testid="stMetric"] { background: var(--dp-card); border: 1px solid var(--dp-line);
                              border-top: 2px solid var(--dp-gold); border-radius: 12px;
                              padding: .85rem 1.05rem .9rem; box-shadow: var(--dp-shadow); }
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] * {
  font-size: .72rem !important; font-weight: 600 !important; letter-spacing: .1em; text-transform: uppercase;
  color: var(--dp-muted) !important; }
div[data-testid="stMetricValue"] { font-family: var(--dp-serif); color: var(--dp-ink); }
section[data-testid="stSidebar"] div[data-testid="stMetric"] { background: rgba(255,255,255,.04);
     border-color: #27426E; border-top-color: #C9A55C; box-shadow: none; }
section[data-testid="stSidebar"] div[data-testid="stMetricValue"] { color: #F7F2E8; }
section[data-testid="stSidebar"] [data-testid="stMetricLabel"] * { color: #B9B3A6 !important; }

/* ---------- question form & containers ---------- */
div[data-testid="stForm"] { background: var(--dp-card); border: 1px solid var(--dp-line) !important;
                            border-radius: 14px; padding: 1.25rem 1.35rem; box-shadow: var(--dp-shadow); }
div[data-testid="stForm"] label p { font-family: var(--dp-serif); font-size: 1.12rem; font-weight: 600;
                                    color: var(--dp-ink); }
div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 14px; }

/* ---------- buttons ---------- */
button[data-testid="stBaseButton-primary"], button[kind="primary"] {
  letter-spacing: .02em; font-weight: 600; box-shadow: 0 6px 16px -8px rgba(19,41,75,.6); }
section.main button[data-testid="stBaseButton-secondary"], div[data-testid="stMain"] button[data-testid="stBaseButton-secondary"] {
  background: var(--dp-card); border: 1px solid var(--dp-line); color: var(--dp-text); text-align: left;
  transition: border-color .15s ease, background .15s ease, transform .15s ease; }
div[data-testid="stMain"] button[data-testid="stBaseButton-secondary"]:hover {
  border-color: var(--dp-gold); background: var(--dp-gold-soft); color: var(--dp-ink); transform: translateY(-1px); }

/* ---------- tabs ---------- */
div[data-baseweb="tab-list"] { gap: .4rem; border-bottom: 1px solid var(--dp-line); }
button[data-baseweb="tab"] p { font-weight: 600; letter-spacing: .01em; }
div[data-baseweb="tab-highlight"] { background-color: var(--dp-gold) !important; height: 2px !important; }

/* ---------- workflow stepper ---------- */
.dp-steps { display: flex; flex-wrap: wrap; gap: .45rem; align-items: center; margin: .4rem 0 1.1rem 0; }
.dp-step { display: inline-flex; align-items: center; gap: .45rem; padding: .36rem .8rem .36rem .5rem;
           border-radius: 999px; font-size: .8rem; font-weight: 600; letter-spacing: .01em;
           border: 1px solid var(--dp-line); background: var(--dp-card); color: var(--dp-idle); }
.dp-step .dot { width: 1.05rem; height: 1.05rem; border-radius: 50%; display: inline-flex; align-items: center;
                justify-content: center; font-size: .62rem; line-height: 1; border: 1.5px solid currentColor; }
.dp-step.pending .dot { opacity: .6; }
.dp-step.done    { background: var(--dp-ink); border-color: var(--dp-ink); color: #F7F2E8; }
.dp-step.done .dot { background: var(--dp-gold); border-color: var(--dp-gold); color: var(--dp-ink); }
.dp-step.done .dot::after { content: "✓"; font-weight: 800; }
.dp-step.active  { background: var(--dp-gold-soft); border-color: var(--dp-gold); color: var(--dp-gold-ink); }
.dp-step.active .dot { background: var(--dp-gold); border-color: var(--dp-gold);
                       box-shadow: 0 0 0 0 rgba(184,146,74,.55); animation: dp-ring 1.6s infinite; }
.dp-step.warn    { background: var(--dp-warn-soft); border-color: #E9CF9C; color: var(--dp-warn); }
.dp-step.warn .dot::after { content: "!"; font-weight: 800; }
.dp-step.failed  { background: var(--dp-bad-soft); border-color: #EBC2C2; color: var(--dp-bad); }
.dp-step.failed .dot::after { content: "×"; font-weight: 800; font-size: .8rem; }
.dp-step.skipped { color: var(--dp-idle); text-decoration: line-through; opacity: .8; }
.dp-arrow { color: #C9BFA9; font-size: .8rem; }
@keyframes dp-ring { 0% { box-shadow: 0 0 0 0 rgba(184,146,74,.55); }
                     70% { box-shadow: 0 0 0 7px rgba(184,146,74,0); }
                     100% { box-shadow: 0 0 0 0 rgba(184,146,74,0); } }
@media (prefers-reduced-motion: reduce) { .dp-step.active .dot { animation: none; } .dp-card { transition: none; } }

/* ---------- agent activity timeline ---------- */
.dp-activity { border-left: 1.5px solid var(--dp-line); margin: .3rem 0 0 .45rem; padding-left: 1.15rem; }
.dp-act { margin: 0 0 .75rem 0; position: relative; font-size: .92rem; line-height: 1.5; color: var(--dp-text); }
.dp-act::before { content: ""; position: absolute; left: -1.55rem; top: .38rem; width: .66rem; height: .66rem;
                  border-radius: 50%; background: var(--dp-ink); border: 2px solid var(--dp-ivory);
                  box-shadow: 0 0 0 1px var(--dp-line); }
.dp-act.error::before  { background: var(--dp-bad); }
.dp-act.review::before { background: var(--dp-gold); }
.dp-act b { color: var(--dp-ink); font-weight: 600; }
.dp-act .t { color: var(--dp-idle); font-size: .74rem; margin-left: .45rem; font-variant-numeric: tabular-nums; }

.dp-empty { color: var(--dp-muted); font-size: .92rem; padding: .7rem 0; font-style: italic; }

/* ---------- misc refinements ---------- */
div[data-testid="stAlert"] { border-radius: 12px; }
div[data-testid="stMain"] div[data-testid="stExpander"] details { border-radius: 12px; background: var(--dp-card); }
section[data-testid="stSidebar"] div[data-testid="stExpander"] details { border-radius: 12px;
     background: rgba(255, 255, 255, .035); border-color: #27426E; }
section[data-testid="stSidebar"] div[data-testid="stExpander"] summary,
section[data-testid="stSidebar"] div[data-testid="stExpander"] summary * { color: #ECE6DA !important; background: transparent; }
div[data-testid="stChatMessage"] { background: transparent; }
div[data-testid="stImage"] img { border-radius: 10px; border: 1px solid var(--dp-line); box-shadow: var(--dp-shadow); }
</style>
"""
