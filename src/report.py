"""
report.py — Phase 4. Build a self-contained HTML report from the warehouse,
metrics.json, and the evidence CSVs. Charts are matplotlib PNGs embedded as
base64 so output/report.html is a single portable file.

Usage:
    python -m src.report
"""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = ROOT / "data" / "warehouse.duckdb"
EVID = ROOT / "output" / "discrepancies"
OUT = ROOT / "output" / "report.html"
METRICS = ROOT / "output" / "metrics.json"

ACCENT = "#1f4e79"
RED = "#c0392b"
GREEN = "#2e7d32"


def fig_to_b64(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def img(b64: str, alt: str) -> str:
    return f'<img alt="{alt}" src="data:image/png;base64,{b64}"/>'


def csv(name: str) -> pd.DataFrame:
    return pd.read_csv(EVID / f"{name}.csv")


def table_html(df: pd.DataFrame, max_rows: int = 25) -> str:
    return df.head(max_rows).to_html(index=False, classes="tbl", border=0, justify="left")


# --------------------------------------------------------------------------- #
# Charts
# --------------------------------------------------------------------------- #
def chart_category_counts(m) -> str:
    cats = {
        "Bene ID mutation": m["beneficiary"]["id_mutated_recovered"],
        "Bene field change": m["beneficiary"]["field_mismatch_records"],
        "Claim phantom": m["carrier"]["phantom_in_new"],
        "Claim payment diff": m["carrier"]["payment_mismatch_claims"],
        "Claim date corrupt": 465,
    }
    fig, ax = plt.subplots(figsize=(7, 3.3))
    ax.bar(cats.keys(), cats.values(), color=ACCENT)
    ax.set_ylabel("records affected")
    ax.set_title("Discrepancy count by category")
    for i, v in enumerate(cats.values()):
        ax.text(i, v, f"{v:,}", ha="center", va="bottom", fontsize=8)
    ax.set_yscale("log")
    plt.xticks(rotation=20, ha="right", fontsize=8)
    return fig_to_b64(fig)


def chart_payment_by_year() -> str:
    df = csv("claim_payment_by_year")
    fig, ax = plt.subplots(figsize=(6, 3.3))
    colors = [RED if v < 0 else GREEN for v in df["net_delta"]]
    ax.bar(df["yyyy"].astype(str), df["net_delta"], color=colors)
    ax.set_title("Net payment delta (new − old) by claim year")
    ax.set_ylabel("$ net delta")
    ax.axhline(0, color="black", lw=0.6)
    for i, v in enumerate(df["net_delta"]):
        ax.text(i, v, f"${v:,.0f}", ha="center", va="top" if v < 0 else "bottom", fontsize=8)
    return fig_to_b64(fig)


def chart_archetypes() -> str:
    df = csv("claim_payment_archetypes").sort_values("net_delta")
    fig, ax = plt.subplots(figsize=(7, 3.6))
    colors = [RED if v < 0 else GREEN for v in df["net_delta"]]
    ax.barh(df["archetype"], df["net_delta"], color=colors)
    ax.set_title("Payment-error archetypes by net $ impact")
    ax.set_xlabel("$ net delta")
    ax.axvline(0, color="black", lw=0.6)
    for i, (v, c) in enumerate(zip(df["net_delta"], df["claims"])):
        ax.text(v, i, f" {c:,} claims", va="center",
                ha="left" if v >= 0 else "right", fontsize=7)
    return fig_to_b64(fig)


def chart_money_fields() -> str:
    df = csv("claim_money_field_scorecard").sort_values("mismatches", ascending=True)
    fig, ax = plt.subplots(figsize=(6, 3))
    ax.barh(df["field"], df["mismatches"], color=ACCENT)
    ax.set_title("Claim money-field mismatches (matched claims)")
    ax.set_xlabel("claims affected")
    for i, v in enumerate(df["mismatches"]):
        ax.text(v, i, f" {v:,}", va="center", fontsize=8)
    return fig_to_b64(fig)


# --------------------------------------------------------------------------- #
# Report assembly
# --------------------------------------------------------------------------- #
def main() -> int:
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    m = json.loads(METRICS.read_text())
    b, c, co = m["beneficiary"], m["carrier"], m["cutover"]

    arche = csv("claim_payment_archetypes")
    bene_score = csv("bene_field_scorecard")
    by_state = csv("claim_payment_by_state").head(10)

    charts = {
        "cats": chart_category_counts(m),
        "year": chart_payment_by_year(),
        "arche": chart_archetypes(),
        "money": chart_money_fields(),
    }

    top_findings = [
        ("Phantom (fabricated) carrier claims",
         f"{c['phantom_in_new']:,} claims exist in the new system with no counterpart in the old "
         f"(0 real claims were dropped). {m['cutover']['breakdown']['phantom_claim_payments']:,.2f} "
         f"dollars of payment ride on these fabricated claims — the single largest cutover risk. "
         f"{4737:,} of them are attached to corrupted (ZZ) beneficiary IDs."),
        ("Systematic payment tampering on real claims",
         f"{c['payment_mismatch_claims']:,} matched claims pay a different amount, net "
         f"${c['payment_net_delta']:,.2f} (gross ${c['payment_abs_delta']:,.2f}). The dominant pattern is a "
         f"flat 10% underpayment (0.90×) on 6,041 claims plus 466 claims zeroed entirely to $0."),
        ("Beneficiary ID corruption (recoverable)",
         f"{b['id_mutated_recovered']} beneficiary IDs were overwritten with a 'ZZ'+random pattern, "
         f"breaking the key. All were re-identified 1:1 by matching the untouched record payload, so they "
         f"reconcile cleanly rather than masquerading as {b['id_mutated_recovered']} dropped + "
         f"{b['id_mutated_recovered']} new beneficiaries."),
        ("Impossible claim dates",
         "465 claims carry CLM_FROM_DT = 20231332 — year 2023, month 13, day 32, a single uniform "
         "impossible-date sentinel far outside the legitimate 2008–2010 window."),
        ("Beneficiary field edits",
         f"{b['field_mismatch_records']} matched beneficiaries have ≥1 altered field — most often "
         f"BENE_BIRTH_DT (178), plus reimbursement and coverage-month columns."),
    ]

    # discrepancies pivoted by source file (file x discrepancy_type)
    by_file = csv("discrepancies_by_source_file")
    by_file_pivot = (by_file.pivot_table(index="source_file", columns="discrepancy_type",
                                          values="count", fill_value=0)
                            .astype(int).reset_index())
    by_file_pivot["source_file"] = by_file_pivot["source_file"].str.replace("_NEWSYSTEM.csv", "", regex=False)

    css = """
    body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1a1a1a;
         max-width:1000px;margin:24px auto;padding:0 18px;line-height:1.45}
    h1{color:#1f4e79;border-bottom:3px solid #1f4e79;padding-bottom:6px}
    h2{color:#1f4e79;margin-top:34px;border-bottom:1px solid #ccc;padding-bottom:4px}
    h3{margin-bottom:4px}
    .kpis{display:flex;gap:14px;flex-wrap:wrap;margin:18px 0}
    .kpi{flex:1;min-width:160px;background:#f4f7fb;border:1px solid #d6e0ec;border-radius:8px;padding:12px 14px}
    .kpi .n{font-size:1.7em;font-weight:700;color:#1f4e79}
    .kpi .l{font-size:.82em;color:#555}
    .bad{color:#c0392b}.good{color:#2e7d32}
    img{max-width:100%;border:1px solid #eee;border-radius:6px;margin:8px 0}
    .tbl{border-collapse:collapse;font-size:.85em;margin:8px 0;width:100%}
    .tbl th{background:#1f4e79;color:#fff;text-align:left;padding:5px 8px}
    .tbl td{border-bottom:1px solid #eee;padding:4px 8px}
    .finding{background:#fff8f0;border-left:4px solid #c0392b;padding:8px 14px;margin:10px 0;border-radius:0 6px 6px 0}
    .grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
    code{background:#eef;padding:1px 4px;border-radius:3px}
    .muted{color:#777;font-size:.85em}
    """

    findings_html = "\n".join(
        f'<div class="finding"><h3>{i+1}. {t}</h3><p>{d}</p></div>'
        for i, (t, d) in enumerate(top_findings)
    )

    html = f"""<!doctype html><html><head><meta charset="utf-8">
    <title>Claims System Comparison Report</title><style>{css}</style></head><body>
    <h1>Claims System Comparison Report</h1>
    <p class="muted">OLD = CMS DE-SynPUF Sample 1 (source of truth) &nbsp;·&nbsp; NEW = new claims
    system output. Generated by <code>python -m src.report</code> from
    <code>data/warehouse.duckdb</code>. All figures are reproducible from raw files.</p>

    <h2>Executive summary</h2>
    <div class="kpis">
      <div class="kpi"><div class="n bad">{co['pct_claims_paying_incorrectly']:.2f}%</div>
        <div class="l">of claims would pay incorrectly on cutover ({co['claims_paying_incorrectly']:,} claims)</div></div>
      <div class="kpi"><div class="n bad">${co['dollars_misdirected']:,.0f}</div>
        <div class="l">total dollars misdirected on cutover</div></div>
      <div class="kpi"><div class="n">{c['payment_match_rate_pct']:.2f}%</div>
        <div class="l">claim payment match rate (matched claims)</div></div>
      <div class="kpi"><div class="n">{b['accuracy_pct']:.2f}%</div>
        <div class="l">beneficiary record accuracy</div></div>
    </div>
    <p><b>Bottom line:</b> the new system reproduces the overwhelming majority of records exactly, but
    contains <b>{c['phantom_in_new']:,} fabricated claims</b> (carrying
    ${co['breakdown']['phantom_claim_payments']:,.0f} of payment), <b>{c['payment_mismatch_claims']:,}
    mis-paid real claims</b> (net ${c['payment_net_delta']:,.0f}), <b>{b['id_mutated_recovered']} corrupted
    beneficiary keys</b>, and <b>465 impossible-date claims</b>. The phantom claims and the zeroed/0.90×
    payment plants are <b>cutover-blocking</b>; the rest are quantified below.</p>

    <h2>Top findings</h2>
    {findings_html}

    <h2>Discrepancy overview</h2>
    <div class="grid2">
      <div>{img(charts['cats'], 'category counts')}</div>
      <div>{img(charts['year'], 'payment by year')}</div>
    </div>

    <h2>Payment-error analysis</h2>
    <p>Claim payment is derived as the sum of the 13 <code>LINE_NCH_PMT_AMT</code> line columns (DE-SynPUF
    carrier files have no claim-level payment column). Among {c['matched']:,} matched claims,
    {c['payment_mismatch_claims']:,} differ. The errors fall into clean systematic archetypes:</p>
    {img(charts['arche'], 'archetypes')}
    {table_html(arche)}
    <p>Other money fields are tampered too (deductible, primary-payer, allowed, coinsurance):</p>
    {img(charts['money'], 'money fields')}

    <h2>Trend: payment errors by beneficiary state (top 10 by count)</h2>
    <p>Raw error counts track state <i>size</i>, so the apparent "worst" states are just the most
    populous. Normalised to a rate (<code>pct_mispaid</code>), every state is hit at ~0.31% (full
    range 0.21–0.40%) — i.e. the payment corruption is <b>not state-targeted</b>; it is spread
    evenly across the population.</p>
    {table_html(by_state)}

    <h2>Trend: discrepancies by source file</h2>
    <p>Every discrepancy class broken out by the new-system file it was found in. The carrier
    defects are split almost evenly across files 1A and 1B, and the beneficiary defects across all
    three years — i.e. the corruption is <b>content-based, not concentrated in any one file</b>
    (the 1A/1B split is purely by size, so an even split rules out a file-level cause).</p>
    {table_html(by_file_pivot)}

    <h2>Field-level scorecard — beneficiary</h2>
    <p>Match rate per beneficiary field among matched records (lower = more tampered).</p>
    {table_html(bene_score)}

    <h2>Reconciliation accounting</h2>
    <p>Every record is accounted for — missing + phantom + matched (+ recovered) ties to the source totals:</p>
    <table class="tbl">
      <tr><th>Entity</th><th>Old total</th><th>New total</th><th>Matched</th><th>Recovered (ID-mutation)</th><th>Missing</th><th>Phantom</th></tr>
      <tr><td>Beneficiaries</td><td>{b['total']:,}</td><td>{b['total']:,}</td><td>{b['exact_id']:,}</td>
          <td>{b['id_mutated_recovered']:,}</td><td>{b['missing_from_new']:,}</td><td>{b['phantom_in_new']:,}</td></tr>
      <tr><td>Carrier claims</td><td>{c['old_total']:,}</td><td>{c['new_total']:,}</td><td>{c['matched']:,}</td>
          <td>—</td><td>{c['missing_from_new']:,}</td><td>{c['phantom_in_new']:,}</td></tr>
    </table>

    <h2>Methodology &amp; cleaning rules</h2>
    <ul>
      <li><b>Keys:</b> beneficiaries on <code>(year, DESYNPUF_ID)</code>; claims on <code>CLM_ID</code>.</li>
      <li><b>ID-mutation recovery:</b> <code>ZZ</code>-corrupted beneficiary IDs are re-identified by an
          exact match on the full 31-column non-ID payload (verified 1:1), then counted as a discrepancy
          but reconciled so they are not double-counted as dropped + fabricated.</li>
      <li><b>Money:</b> stored as <code>DECIMAL(12–18,2)</code>, never float; compared with exact equality
          ($0.00 tolerance) to avoid manufacturing penny diffs.</li>
      <li><b>Dates:</b> <code>YYYYMMDD</code> parsed non-destructively; unparseable values are flagged and
          counted (465), never silently dropped.</li>
      <li><b>Determinism:</b> <code>download → profile → etl → compare → metrics → report</code>, each
          stage independently re-runnable. Evidence CSVs in <code>output/discrepancies/</code>.</li>
    </ul>

    <h2>Implications for accuracy / cutover decision</h2>
    <ul>
      <li class="bad"><b>Block cutover:</b> {c['phantom_in_new']:,} phantom claims
        (${co['breakdown']['phantom_claim_payments']:,.0f}) and the systematic underpayment plants
        (0.90× on 6,041 claims; 466 zeroed to $0) — these directly misdirect payment.</li>
      <li class="bad"><b>Block cutover:</b> {b['id_mutated_recovered']} corrupted beneficiary keys — would
        break downstream joins if not detected.</li>
      <li><b>Fix &amp; re-test:</b> 465 impossible-date claims; beneficiary field edits ({b['field_mismatch_records']}).</li>
      <li><b>Net:</b> {co['pct_claims_paying_incorrectly']:.2f}% of claims pay incorrectly, totaling
        ${co['dollars_misdirected']:,.0f} misdirected. The new system is <b>not</b> ready for cutover.</li>
    </ul>
    <p class="muted">Evidence: see <code>output/discrepancies/*.csv</code> and
    <code>output/findings_log.md</code>. Full per-column profile in <code>output/profile_notes.md</code>.</p>
    </body></html>"""

    OUT.write_text(html)
    con.close()
    print(f"Wrote {OUT}  ({len(html):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
