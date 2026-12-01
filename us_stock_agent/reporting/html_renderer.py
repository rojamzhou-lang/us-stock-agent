"""Self-contained zero-CDN responsive HTML report generator."""

from __future__ import annotations

import html

from us_stock_agent.models import DailyReport
from us_stock_agent.reporting.markdown_renderer import format_dual_timezone


def _esc(val: object) -> str:
    return html.escape(str(val)) if val is not None else ""


def _action_class(action: str) -> str:
    if action in {"强烈买入", "买入"}:
        return "badge-buy"
    if action == "观望":
        return "badge-hold"
    return "badge-sell"


def render_html_report(report: DailyReport) -> str:
    """Render a sleek, standalone HTML dashboard requiring no external CSS/JS."""
    buys = sum(1 for s in report.stocks if s.dashboard.action in {"强烈买入", "买入"})
    holds = sum(1 for s in report.stocks if s.dashboard.action == "观望")
    sells = sum(1 for s in report.stocks if s.dashboard.action in {"减仓", "卖出"})

    overview_rows = []
    stock_cards = []

    for s in report.stocks:
        d = s.dashboard
        t = s.technical
        rv = s.risk_verdict
        lv = d.sniper_levels
        chg_cls = "pos" if t.change_pct_1d >= 0 else "neg"
        b_cls = _action_class(d.action)

        overview_rows.append(
            f"""
            <tr>
              <td><strong>{_esc(s.ticker)}</strong><br><span class="muted">{_esc(s.company_name)}</span></td>
              <td>${t.close:.2f}<br><span class="{chg_cls}">{t.change_pct_1d:+.2f}%</span></td>
              <td><span class="badge {b_cls}">{_esc(d.action)}</span></td>
              <td><strong>{d.score}</strong>/100</td>
              <td>{_esc(d.trend_status)}</td>
              <td>${lv.ideal_entry_low:.2f} - ${lv.ideal_entry_high:.2f}</td>
              <td>${lv.stop_loss:.2f}</td>
              <td>${lv.target_price:.2f}</td>
              <td>{lv.risk_reward_ratio:.2f}:1</td>
              <td>{_esc(rv.risk_level)} ({rv.max_position_pct}%)</td>
            </tr>
            """
        )

        guardrail_html = "".join(
            f'<div class="alert-banner">🛡️ {_esc(ov)}</div>' for ov in rv.guardrail_overrides
        )
        mem_html = ""
        if s.previous_memory:
            pm = s.previous_memory
            mem_html = (
                f'<div class="memory-pill">🕒 较上次 ({_esc(pm.run_date)} · {_esc(pm.action)} @ ${pm.close_price:.2f}) '
                f'涨跌 <strong>{pm.price_change_since_pct:+.2f}%</strong></div>'
            )

        checklist_html = "".join(
            f'<li class="ck-{_esc(c.status.lower())}"><strong>{_esc(c.name)}</strong> [{_esc(c.status)}]: {_esc(c.detail)}</li>'
            for c in d.checklist
        )
        specialists_html = "".join(
            f"""
            <div class="sub-box">
              <h5>{_esc(r.role)} · <span class="muted">{_esc(r.stance)} ({r.score}/100)</span></h5>
              <p>{_esc(r.summary)}</p>
              <ul>{"".join(f"<li>{_esc(p)}</li>" for p in r.key_points)}</ul>
            </div>
            """
            for r in s.analyst_reports
        )

        stock_cards.append(
            f"""
            <section class="card stock-card">
              <div class="card-head">
                <div>
                  <h3>{_esc(s.ticker)} <span class="muted">· {_esc(s.company_name)}</span></h3>
                  <div class="muted">引擎: {_esc(s.engine_used)} · {_esc(t.ma_alignment)}</div>
                </div>
                <div class="score-wrap">
                  <span class="badge {b_cls}">{_esc(d.action)}</span>
                  <span class="score-num">{d.score}<span>/100</span></span>
                </div>
              </div>
              <p class="conclusion">{_esc(d.one_line_conclusion)}</p>
              {mem_html}
              {guardrail_html}
              <div class="sniper-grid">
                <div><span class="lbl">最新收盘</span><strong>${t.close:.2f} <small class="{chg_cls}">({t.change_pct_1d:+.2f}%)</small></strong></div>
                <div><span class="lbl">理想买点</span><strong>${lv.ideal_entry_low:.2f} - ${lv.ideal_entry_high:.2f}</strong></div>
                <div><span class="lbl">止损防守</span><strong>${lv.stop_loss:.2f}</strong></div>
                <div><span class="lbl">目标价位</span><strong>${lv.target_price:.2f}</strong></div>
                <div><span class="lbl">盈亏比 / 仓位上限</span><strong>{lv.risk_reward_ratio:.2f}:1 · {rv.max_position_pct}%</strong></div>
              </div>
              <div class="advice-grid">
                <div class="advice-box"><strong>空仓建议</strong><p>{_esc(d.advice_no_position)}</p></div>
                <div class="advice-box"><strong>持仓建议</strong><p>{_esc(d.advice_holding)}</p></div>
              </div>
              <details>
                <summary>展开多空辩论、专家报告与检查清单</summary>
                <div class="details-body">
                  <h4>交易纪律检查清单</h4>
                  <ul class="checklist">{checklist_html}</ul>
                  <h4>多空研究辩论 ({_esc(s.debate.winner)})</h4>
                  <div class="debate-grid">
                    <div class="bull-box"><strong>🐂 多头 (Bull)</strong><p>{_esc(s.debate.bull.thesis)}</p><ul>{"".join(f"<li>{_esc(a)}</li>" for a in s.debate.bull.key_arguments)}</ul></div>
                    <div class="bear-box"><strong>🐻 空头 (Bear)</strong><p>{_esc(s.debate.bear.thesis)}</p><ul>{"".join(f"<li>{_esc(a)}</li>" for a in s.debate.bear.key_arguments)}</ul></div>
                  </div>
                  <p class="muted"><strong>辩论裁决：</strong>{_esc(s.debate.synthesis)}</p>
                  <h4>专家团队分项报告</h4>
                  {specialists_html}
                </div>
              </details>
            </section>
            """
        )

    sector_bars = ""
    for sec in report.macro.sectors:
        width = min(100, int(abs(sec.change_pct_1d) * 25) + 8)
        bar_cls = "bar-pos" if sec.change_pct_1d >= 0 else "bar-neg"
        sector_bars += (
            f'<div class="sec-row"><span class="sec-name">{_esc(sec.symbol)} {_esc(sec.name)}</span>'
            f'<div class="sec-track"><div class="sec-fill {bar_cls}" style="width:{width}%"></div></div>'
            f'<span class="sec-val">{sec.change_pct_1d:+.2f}%</span></div>'
        )

    citations_html = "".join(
        f'<li><code>[{_esc(c.id)}]</code> <strong>{_esc(c.source)}</strong>: '
        + (f'<a href="{_esc(c.url)}" target="_blank" rel="noopener">{_esc(c.title)}</a>' if c.url else _esc(c.title))
        + (f' <span class="muted">({_esc(c.date)})</span>' if c.date else "")
        + "</li>"
        for c in report.citations
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>美股每日 AI 投研决策报告 - {_esc(report.run_date)}</title>
<style>
  :root {{ --bg:#0b1020; --card:#121933; --border:#253159; --text:#e8eefc; --muted:#95a3c6; --pos:#22c55e; --neg:#ef4444; --warn:#f59e0b; --accent:#60a5fa; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .container {{ max-width:1180px; margin:0 auto; padding:24px 16px 48px; }}
  header {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-end; gap:12px; margin-bottom:20px; }}
  h1 {{ margin:0; font-size:1.65rem; }}
  .muted {{ color:var(--muted); font-size:0.88rem; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-bottom:20px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:14px 16px; }}
  .kpi .lbl {{ font-size:0.82rem; color:var(--muted); display:block; }}
  .kpi .val {{ font-size:1.35rem; font-weight:700; margin-top:4px; display:block; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:18px; margin-bottom:18px; }}
  table {{ width:100%; border-collapse:collapse; font-size:0.9rem; }}
  th, td {{ padding:10px 8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:middle; }}
  th {{ color:var(--muted); font-weight:600; font-size:0.8rem; text-transform:uppercase; }}
  .table-wrap {{ overflow-x:auto; }}
  .badge {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:0.8rem; font-weight:600; }}
  .badge-buy {{ background:rgba(34,197,94,.18); color:#4ade80; border:1px solid rgba(34,197,94,.4); }}
  .badge-hold {{ background:rgba(245,158,11,.18); color:#fbbf24; border:1px solid rgba(245,158,11,.4); }}
  .badge-sell {{ background:rgba(239,68,68,.18); color:#f87171; border:1px solid rgba(239,68,68,.4); }}
  .pos {{ color:var(--pos); }} .neg {{ color:var(--neg); }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }}
  .card-head h3 {{ margin:0; font-size:1.2rem; }}
  .score-wrap {{ display:flex; align-items:center; gap:12px; }}
  .score-num {{ font-size:1.45rem; font-weight:800; }}
  .score-num span {{ font-size:0.85rem; color:var(--muted); font-weight:500; }}
  .conclusion {{ font-size:1rem; margin:12px 0; padding:10px 12px; background:rgba(96,165,250,.08); border-left:3px solid var(--accent); border-radius:6px; }}
  .alert-banner {{ background:rgba(245,158,11,.14); border:1px solid rgba(245,158,11,.4); color:#fcd34d; padding:8px 12px; border-radius:8px; margin-bottom:10px; font-size:0.9rem; }}
  .memory-pill {{ font-size:0.85rem; color:#cbd5e1; margin-bottom:10px; }}
  .sniper-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:10px; background:rgba(255,255,255,.02); padding:12px; border-radius:10px; margin:10px 0; }}
  .sniper-grid .lbl {{ display:block; font-size:0.78rem; color:var(--muted); }}
  .advice-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:12px; margin:12px 0; }}
  .advice-box {{ background:rgba(255,255,255,.03); padding:10px 12px; border-radius:8px; border:1px solid var(--border); }}
  .advice-box p {{ margin:4px 0 0; font-size:0.9rem; }}
  details {{ margin-top:10px; border-top:1px solid var(--border); padding-top:10px; }}
  summary {{ cursor:pointer; color:var(--accent); font-weight:600; font-size:0.92rem; }}
  .debate-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:12px; margin:8px 0; }}
  .bull-box {{ background:rgba(34,197,94,.07); border:1px solid rgba(34,197,94,.28); border-radius:8px; padding:10px 12px; }}
  .bear-box {{ background:rgba(239,68,68,.07); border:1px solid rgba(239,68,68,.28); border-radius:8px; padding:10px 12px; }}
  .sub-box {{ margin-top:10px; padding:10px 12px; background:rgba(255,255,255,.02); border-radius:8px; }}
  .sub-box h5 {{ margin:0 0 6px; font-size:0.95rem; }}
  .sec-row {{ display:flex; align-items:center; gap:10px; margin:5px 0; font-size:0.86rem; }}
  .sec-name {{ width:210px; flex-shrink:0; }}
  .sec-track {{ flex:1; height:8px; background:#1b2547; border-radius:999px; overflow:hidden; }}
  .sec-fill {{ height:100%; border-radius:999px; }}
  .bar-pos {{ background:var(--pos); }} .bar-neg {{ background:var(--neg); }}
  .sec-val {{ width:64px; text-align:right; font-variant-numeric:tabular-nums; }}
  a {{ color:var(--accent); }}
  footer {{ text-align:center; color:var(--muted); font-size:0.82rem; margin-top:24px; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>📈 美股每日 AI 投研决策报告</h1>
      <div class="muted">美股收盘交易日: {_esc(report.run_date)} · 生成时间: {_esc(format_dual_timezone(report.generated_at_utc))} · 模式: {_esc(report.mode)} · 引擎: {_esc(report.model_used)}</div>
    </div>
  </header>

  <div class="kpi-grid">
    <div class="kpi"><span class="lbl">覆盖标的</span><span class="val">{len(report.stocks)} 只</span></div>
    <div class="kpi"><span class="lbl">买入 / 观望 / 减卖</span><span class="val"><span class="pos">{buys}</span> / {holds} / <span class="neg">{sells}</span></span></div>
    <div class="kpi"><span class="lbl">市场环境</span><span class="val">{_esc(report.macro.market_regime)}</span></div>
    <div class="kpi"><span class="lbl">VIX / 10Y美债</span><span class="val">{report.macro.vix or 'N/A'} / {report.macro.us10y_yield or 'N/A'}%</span></div>
  </div>

  <section class="card">
    <h2>🎯 AI 决策仪表盘总览</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>标的</th><th>现价</th><th>建议</th><th>评分</th><th>趋势</th><th>理想买点</th><th>止损</th><th>目标</th><th>盈亏比</th><th>风险/仓位</th></tr>
        </thead>
        <tbody>{''.join(overview_rows)}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>🌍 美股宏观与 SPDR 板块轮动</h2>
    <p>{_esc(report.macro.macro_brief)}</p>
    <p class="muted">FRED 免费宏观序列：联邦基金利率 {report.macro.fred_fedfunds or 'N/A'}% · CPI同比 {report.macro.fred_cpi_yoy or 'N/A'}% · 失业率 {report.macro.fred_unrate or 'N/A'}% · 10Y-2Y利差 {report.macro.fred_t10y2y or 'N/A'}%</p>
    {sector_bars}
  </section>

  {''.join(stock_cards)}

  <section class="card">
    <h2>📚 数据来源索引</h2>
    <ul>{citations_html}</ul>
  </section>

  <footer>免责声明：本报告基于公开免费数据（Yahoo Finance、SEC EDGAR、FRED、Google News）生成，仅供研究与学习参考，不构成投资建议。</footer>
</div>
</body>
</html>"""
