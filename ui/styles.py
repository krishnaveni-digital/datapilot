"""Global CSS. Only static styles live here - never interpolate user content into it."""

CSS = """
<style>
:root {
  --dp-ink: #0F172A; --dp-muted: #64748B; --dp-line: #E2E8F0; --dp-card: #FFFFFF;
  --dp-brand: #4338CA; --dp-brand-soft: #EEF2FF;
  --dp-ok: #15803D; --dp-ok-soft: #DCFCE7; --dp-warn: #B45309; --dp-warn-soft: #FEF3C7;
  --dp-bad: #B91C1C; --dp-bad-soft: #FEE2E2; --dp-idle: #94A3B8; --dp-idle-soft: #F1F5F9;
}
.block-container { padding-top: 2rem; max-width: 1200px; }
.dp-hero h1 { font-size: 2.1rem; font-weight: 750; letter-spacing: -0.02em; margin: 0 0 .25rem 0; color: var(--dp-ink); }
.dp-hero p  { color: var(--dp-muted); font-size: 1.05rem; margin: 0; }
.dp-brand { font-weight: 750; font-size: 1.35rem; letter-spacing: -0.01em; color: var(--dp-ink); }
.dp-brand span { color: var(--dp-brand); }
.dp-tag { color: var(--dp-muted); font-size: .85rem; margin-top: -.2rem; }

.dp-card { background: var(--dp-card); border: 1px solid var(--dp-line); border-radius: 12px;
           padding: 1rem 1.1rem; height: 100%; }
.dp-card h4 { margin: .2rem 0 .35rem 0; font-size: 1rem; color: var(--dp-ink); }
.dp-card p  { margin: 0; color: var(--dp-muted); font-size: .9rem; line-height: 1.45; }
.dp-card .dp-icon { font-size: 1.3rem; }

/* Workflow stepper */
.dp-steps { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; margin: .25rem 0 1rem 0; }
.dp-step { display: inline-flex; align-items: center; gap: .35rem; padding: .32rem .7rem;
           border-radius: 999px; font-size: .82rem; font-weight: 600; border: 1px solid transparent; }
.dp-step .dot { width: .5rem; height: .5rem; border-radius: 50%; background: currentColor; }
.dp-step.pending { background: var(--dp-idle-soft); color: var(--dp-idle); }
.dp-step.active  { background: var(--dp-brand-soft); color: var(--dp-brand); border-color: var(--dp-brand); }
.dp-step.active .dot { animation: dp-pulse 1.1s infinite; }
.dp-step.done    { background: var(--dp-ok-soft); color: var(--dp-ok); }
.dp-step.warn    { background: var(--dp-warn-soft); color: var(--dp-warn); }
.dp-step.failed  { background: var(--dp-bad-soft); color: var(--dp-bad); }
.dp-step.skipped { background: var(--dp-idle-soft); color: var(--dp-idle); text-decoration: line-through; }
.dp-arrow { color: var(--dp-idle); font-size: .8rem; }
@keyframes dp-pulse { 0%,100% { opacity: 1 } 50% { opacity: .25 } }

/* Agent activity timeline */
.dp-activity { border-left: 2px solid var(--dp-line); margin-left: .4rem; padding-left: 1rem; }
.dp-act { margin: 0 0 .65rem 0; position: relative; font-size: .92rem; }
.dp-act::before { content: ""; position: absolute; left: -1.38rem; top: .35rem; width: .62rem; height: .62rem;
                  border-radius: 50%; background: var(--dp-brand); border: 2px solid #fff; }
.dp-act.error::before { background: var(--dp-bad); }
.dp-act.review::before { background: var(--dp-ok); }
.dp-act b { color: var(--dp-ink); }
.dp-act .t { color: var(--dp-muted); font-size: .78rem; margin-left: .4rem; }

.dp-empty { color: var(--dp-muted); font-size: .92rem; padding: .6rem 0; }
div[data-testid="stMetric"] { background: var(--dp-card); border: 1px solid var(--dp-line);
                              border-radius: 12px; padding: .7rem .9rem; }
</style>
"""
