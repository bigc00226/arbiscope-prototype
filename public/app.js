'use strict';
/*
 * ArbiScope — prototype dashboard (vanilla JS, no build step).
 *
 * The browser is only the view: every price, decision and paper fill comes
 * from the Python engine (POST /api/scan). The browser keeps the paper
 * ledger and the risk state between scans (localStorage) and sends the
 * state back with each scan, so the engine stays stateless on Vercel.
 */

// ====================================================================== constants
const API = '/api/scan';
const KEY = (k) => `arbiscope.v1.${k}`;
const DEFAULT_SETTINGS = {
  chains: ['arbitrum', 'base'],
  venues: ['uniswap_v3', 'pancakeswap_v3', 'sushiswap_v3', 'camelot_v3', 'aerodrome_slipstream', 'aerodrome_v2'],
  strategies: { dex_dex: true, cex_dex: true },
  lot_jpy: 150000,
  min_net_profit_jpy: 30,
  max_slippage_bps: 30,
  max_price_impact_bps: 40,
  daily_loss_limit_jpy: 3000,
  max_consecutive_reverts: 5,
  max_executions_per_scan: 2,
  use_flashloan: true,
  cex_taker_fee_bps: 10,
  cex_rebalance_bps: 5,
  mode: 'live',
  interval_sec: 4,
};
const VENUES = [
  ['uniswap_v3', 'Uniswap V3', 'Arbitrum・Base'],
  ['pancakeswap_v3', 'PancakeSwap V3', 'Arbitrum・Base'],
  ['sushiswap_v3', 'SushiSwap V3', 'Arbitrum'],
  ['camelot_v3', 'Camelot V3', 'Arbitrum'],
  ['aerodrome_slipstream', 'Aerodrome CL', 'Base'],
  ['aerodrome_v2', 'Aerodrome', 'Base'],
];
const CHAINS = [['arbitrum', 'Arbitrum'], ['base', 'Base']];
const PAGES = {
  dashboard: ['ダッシュボード', '全戦略の稼働状況と損益（ペーパー）'],
  monitor: ['価格差モニター', 'DEX・CEX間の価格差を、手数料・ガス控除後の純利益で判定'],
  trades: ['約定履歴', 'ペーパー執行のログ・損益内訳'],
  risk: ['リスク管理', '接続の健全性・自動停止・緊急停止'],
  settings: ['戦略設定', '売買条件・実行方式・リスク上限'],
  architecture: ['システム構成', 'このプロトタイプの仕組みと本番版への移行'],
};
const DECISION = {
  execute: ['実行', 'execute'], candidate: ['実行候補', 'execute'], watch: ['検知', 'watch'], skip: ['見送り', 'skip'],
};
const STATUS = { success: ['成功', 'success'], revert: ['Revert', 'revert'], loss: ['損失', 'loss'] };

// ====================================================================== storage
const store = {
  get(k, d) {
    try { const v = localStorage.getItem(KEY(k)); return v == null ? d : JSON.parse(v); } catch (e) { return d; }
  },
  set(k, v) { try { localStorage.setItem(KEY(k), JSON.stringify(v)); } catch (e) { /* quota */ } },
};

function mergeSettings(s) {
  const out = JSON.parse(JSON.stringify(DEFAULT_SETTINGS));
  if (!s || typeof s !== 'object') return out;
  for (const k of Object.keys(out)) {
    if (s[k] === undefined) continue;
    if (k === 'strategies') Object.assign(out.strategies, s.strategies || {});
    else out[k] = s[k];
  }
  return out;
}

// ====================================================================== app state
const App = {
  settings: mergeSettings(store.get('settings', null)),
  state: { live: store.get('state.live', null), scenario: store.get('state.scenario', null) },
  ledger: { live: store.get('ledger.live', []), scenario: store.get('ledger.scenario', []) },
  alerts: store.get('alerts', []),
  introClosed: store.get('intro_closed', false),
  last: null,
  lastOkAt: 0,
  session: { scans: 0, msSum: 0, routes: 0, candidates: 0, executed: 0, reasons: {}, started: Date.now() },
  history: {},
  pending: null,
  inflight: false,
  timer: null,
  errors: 0,
  lastError: null,
  page: 'dashboard',
  selected: null,
  filters: { monChain: 'all', monStrat: 'all', trPeriod: 'today', trStrat: 'all', trStatus: 'all', trData: 'all' },
  draft: null,
};

// ====================================================================== helpers
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const sum = (arr, f) => arr.reduce((a, x) => a + (f(x) || 0), 0);
const fxRate = () => (App.last && App.last.fx ? App.last.fx.rate : 150);
const mode = () => App.settings.mode;
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const chainLabel = (c) => ({ arbitrum: 'Arbitrum', base: 'Base' }[c] || c);
const stratLabel = (s) => (s === 'dex_dex' ? 'DEX⇄DEX' : 'CEX⇄DEX');
const stratTag = (s) => `<span class="tag ${s === 'dex_dex' ? 's-dex' : 's-cex'}">${stratLabel(s)}</span>`;
const chainTag = (c) => `<span class="tag ${esc(c)}">${esc(chainLabel(c))}</span>`;
const cls = (v) => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');
const isMobile = () => window.matchMedia('(max-width: 860px)').matches;

function yen(v, sign = false) {
  if (v == null || !isFinite(v)) return '—';
  const a = Math.abs(v);
  const s = a < 10 && a !== 0
    ? a.toLocaleString('ja-JP', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
    : Math.round(a).toLocaleString('ja-JP');
  const pre = v < 0 && s !== '0' && s !== '0.0' ? '−' : sign && v > 0 ? '+' : '';
  return `${pre}¥${s}`;
}
function bps(v, d = 1) { return v == null || !isFinite(v) ? '—' : `${v.toFixed(d)}bps`; }
function px(v) {
  if (v == null || !isFinite(v)) return '—';
  const a = Math.abs(v);
  if (a >= 1000) return v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (a >= 1) return v.toFixed(4);
  return v.toPrecision(5);
}
function usdFmt(v) {
  if (v == null || !isFinite(v)) return '—';
  if (Math.abs(v) >= 1000) return '$' + v.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (Math.abs(v) >= 1) return '$' + v.toFixed(2);
  return '$' + v.toPrecision(3);
}
function tJST(ts, withDate = false) {
  const iso = new Date(ts + 9 * 3600e3).toISOString();
  return withDate ? `${iso.slice(5, 7)}/${iso.slice(8, 10)} ${iso.slice(11, 19)}` : iso.slice(11, 19);
}
const dayJST = (ts) => new Date(ts + 9 * 3600e3).toISOString().slice(0, 10);
const reasonKey = (r) => String(r || '').replace(/（[^）]*）/g, '').trim();
const routeKey = (chain, pair, strategy) => `${chain}|${pair}|${strategy}`;

function toast(msg, kind = '') {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $('#toast').appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function pushAlert(level, message, ts = Date.now()) {
  const dup = App.alerts.find((a) => a.message === message && ts - a.ts < 60000);
  if (dup) return;
  App.alerts.unshift({ ts, level, message, mode: mode() });
  App.alerts = App.alerts.slice(0, 300);
  store.set('alerts', App.alerts);
  if (level === 'critical') toast(message, 'bad');
}

// ====================================================================== scan loop
async function scan() {
  if (App.inflight) return;
  if (document.hidden) { render(); return; }
  App.inflight = true;
  const m = mode();
  const body = { settings: App.settings, state: App.state[m], command: App.pending };
  App.pending = null;
  try {
    const ctl = new AbortController();
    const to = setTimeout(() => ctl.abort(), 30000);
    const res = await fetch(API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: ctl.signal,
    });
    clearTimeout(to);
    let data;
    try { data = await res.json(); } catch (e) { throw new Error(`HTTP ${res.status}`); }
    if (data.state) { App.state[data.mode || m] = data.state; store.set(`state.${data.mode || m}`, data.state); }
    (data.alerts || []).forEach((a) => pushAlert(a.level, a.message, a.ts));
    if (!data.ok) throw new Error(data.error || 'スキャンに失敗しました');
    ingest(data);
    App.errors = 0;
    App.lastError = null;
  } catch (e) {
    App.errors += 1;
    App.lastError = e.name === 'AbortError' ? 'タイムアウト（30秒）' : e.message;
    if (App.errors === 1 || App.errors % 5 === 0) pushAlert('warn', `スキャン失敗: ${App.lastError}`);
  } finally {
    App.inflight = false;
    schedule();
    render();
  }
}

function schedule(delay) {
  clearTimeout(App.timer);
  const base = Math.max(2, Number(App.settings.interval_sec) || 4) * 1000;
  const d = delay != null ? delay : App.errors ? Math.min(30000, base * 2 ** Math.min(App.errors, 3)) : base;
  App.timer = setTimeout(scan, d);
}

function scanNow() { schedule(0); }

function ingest(data) {
  const m = data.mode;
  App.last = data;
  App.lastOkAt = Date.now();
  const S = App.session;
  S.scans += 1;
  S.msSum += data.timings.total_ms;
  S.routes += data.stats.routes;

  for (const p of data.pairs) {
    for (const r of p.routes) {
      const k = reasonKey(r.decision === 'execute' ? '実行（ペーパー）' : r.reason);
      S.reasons[k] = (S.reasons[k] || 0) + 1;
      if (r.decision === 'execute' || r.decision === 'candidate') S.candidates += 1;
      const hk = routeKey(p.chain, p.pair, r.strategy);
      const h = App.history[hk] || (App.history[hk] = []);
      h.push({ t: data.ts, bps: (r.net_usd / p.lot_usd) * 1e4, jpy: r.net_jpy });
      if (h.length > 180) h.shift();
    }
  }
  if (data.executions.length) {
    const rate = data.fx.rate;
    for (const t of data.executions) {
      t.fx = rate;
      t.mode = m;
      App.ledger[m].unshift(t);
      S.executed += 1;
      const ok = t.status === 'success';
      toast(`${ok ? '約定' : t.status === 'revert' ? 'Revert' : '損失'}：${t.pair} ${yen(t.net_jpy, true)}${t.simulated ? '（模擬）' : ''}`,
        ok ? 'ok' : 'warn');
    }
    App.ledger[m] = App.ledger[m].slice(0, 3000);
    store.set(`ledger.${m}`, App.ledger[m]);
  }
}

// ====================================================================== charts (SVG)
function niceTicks(min, max, n = 4) {
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  const step0 = span / n;
  const mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((x) => x * mag).find((x) => x >= step0) || step0;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toFixed(10));
  return ticks;
}

function lineChart(el, points, opt = {}) {
  if (!el) return;
  const W = Math.max(280, el.clientWidth || 600);
  const H = opt.height || 240;
  const pad = { l: opt.padL || 64, r: 14, t: 12, b: 26 };
  if (!points.length) { el.innerHTML = ''; return; }
  const xs = points.map((p) => p.x);
  let ys = points.map((p) => p.y).concat((opt.refs || []).map((r) => r.y));
  if (opt.zero !== false) ys = ys.concat([0]);
  const ticks = niceTicks(Math.min(...ys), Math.max(...ys));
  const y0 = ticks[0];
  const y1 = ticks[ticks.length - 1];
  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs) === x0 ? x0 + 1 : Math.max(...xs);
  const X = (x) => pad.l + ((x - x0) / (x1 - x0)) * (W - pad.l - pad.r);
  const Y = (y) => pad.t + (1 - (y - y0) / (y1 - y0)) * (H - pad.t - pad.b);
  const fmtY = opt.yFmt || ((v) => v);
  const fmtX = opt.xFmt || ((t) => (x1 - x0 < 15 * 60e3 ? tJST(t) : (x1 - x0 > 86400e3 ? tJST(t, true).slice(0, 11) : tJST(t).slice(0, 5))));
  const color = opt.color || '#5b8cff';
  let g = '';
  for (const t of ticks) {
    g += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${Y(t)}" y2="${Y(t)}" stroke="#1b2740" stroke-width="1"/>`;
    g += `<text x="${pad.l - 8}" y="${Y(t) + 4}" text-anchor="end">${esc(fmtY(t))}</text>`;
  }
  const nx = Math.max(2, Math.min(5, points.length, Math.floor((W - pad.l - pad.r) / 90)));
  for (let i = 0; i < nx; i++) {
    const x = x0 + ((x1 - x0) * i) / Math.max(1, nx - 1);
    g += `<text x="${X(x)}" y="${H - 6}" text-anchor="${i === 0 ? 'start' : i === nx - 1 ? 'end' : 'middle'}">${esc(fmtX(x))}</text>`;
  }
  for (const r of opt.refs || []) {
    g += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${Y(r.y)}" y2="${Y(r.y)}" stroke="${r.color}" stroke-dasharray="5 4" stroke-width="1.2"/>`;
    if (r.label) g += `<text x="${W - pad.r - 4}" y="${Y(r.y) - 5}" text-anchor="end" style="fill:${r.color}">${esc(r.label)}</text>`;
  }
  const path = points.map((p, i) => `${i ? 'L' : 'M'}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`).join('');
  const id = `grad${Math.random().toString(36).slice(2, 8)}`;
  let area = '';
  if (opt.area !== false) {
    const base = Y(Math.max(y0, Math.min(0, y1)));
    area = `<defs><linearGradient id="${id}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".32"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
      <path d="${path}L${X(points[points.length - 1].x)},${base}L${X(points[0].x)},${base}Z" fill="url(#${id})"/>`;
  }
  const dots = opt.dots ? points.map((p) => `<circle cx="${X(p.x)}" cy="${Y(p.y)}" r="2.6" fill="${p.c || color}"/>`).join('') : '';
  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${g}${area}<path d="${path}" fill="none" stroke="${color}" stroke-width="2"/>${dots}</svg>`;
}

// ====================================================================== shell
function render() {
  renderShell();
  const fn = {
    dashboard: renderDashboard, monitor: renderMonitor, trades: renderTrades, risk: renderRisk,
    settings: renderSettingsLive, architecture: renderArchitecture,
  }[App.page];
  if (fn) fn();
}

function statusPill() {
  const st = App.state[mode()] || {};
  if (App.errors && Date.now() - App.lastOkAt > 15000) return ['bad', '接続エラー'];
  if (document.hidden) return ['idle', '一時停止（タブ非表示）'];
  if (!App.last) return ['idle', '接続中…'];
  if (st.halted) return ['bad', '実行停止中（監視は継続）'];
  return ['ok', '稼働中'];
}

function renderShell() {
  const [title, sub] = PAGES[App.page];
  $('#page-title').textContent = title;
  $('#page-sub').textContent = sub;
  $$('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.page === App.page));
  const [c, t] = statusPill();
  const sp = $('#status-pill');
  sp.className = `pill ${c}`;
  sp.textContent = t;
  const mp = $('#mode-pill');
  if (mode() === 'scenario') { mp.className = 'pill warn noicon'; mp.textContent = '検証モード（模擬ショック）'; }
  else { mp.className = 'pill info noicon'; mp.textContent = 'ペーパートレード'; }
  const L = App.last;
  $('#chain-chips').innerHTML = L ? Object.entries(L.chains).map(([k, c]) =>
    `<span class="chip" title="最新ブロック ・ ガス ${c.gas_gwei ? c.gas_gwei.toFixed(4) : '—'} gwei ・ RPC: ${esc(c.rpc_host || '-')}">${esc(c.label)} <b class="mono">#${c.block ? c.block.toLocaleString() : '—'}</b></span>`).join(' ') : '';
  $('#side-lot').textContent = yen(App.settings.lot_jpy);
  $('#side-fx').textContent = L ? `${L.fx.rate.toFixed(2)}${L.fx.fallback ? '（仮）' : ''}` : '—';
  $('#side-mode').textContent = mode() === 'scenario' ? '検証モード（模擬）' : 'ペーパートレード';

  const st = App.state[mode()] || {};
  let b = '';
  if (mode() === 'scenario') {
    b += `<div class="banner scenario"><div><b>検証モード：</b>実際の市場データに、大口注文で価格が動いたような模擬的な価格ショックを加え、「検知 → 実行 → Revert → 自動停止」の流れを確認するモードです。このモードの損益は実績ではありません（約定履歴も通常モードと別に保存されます）。</div><button class="btn small" data-act="mode-live">通常モードに戻す</button></div>`;
  }
  if (st.halted) {
    b += `<div class="banner halt"><div><b>実行停止中：</b>${esc(st.halt_reason || '')}。価格の監視と判定は続けていますが、新しい約定は行いません。</div><button class="btn small" data-act="resume">実行を再開</button></div>`;
  }
  if (App.errors && App.lastError) {
    b += `<div class="banner error"><div><b>スキャンに失敗しています：</b>${esc(App.lastError)}（自動で再試行します）</div></div>`;
  }
  $('#banners').innerHTML = b;
}

function tickClock() {
  const ago = App.lastOkAt ? Math.round((Date.now() - App.lastOkAt) / 1000) : null;
  $('#clock').textContent = `${tJST(Date.now())} JST${ago != null ? ` · 更新 ${ago}秒前` : ''}`;
}

// ====================================================================== dashboard
function bestRoutes(limit = 5) {
  if (!App.last) return [];
  const rows = [];
  for (const p of App.last.pairs) for (const r of p.routes) rows.push({ p, r });
  rows.sort((a, b) => b.r.net_jpy - a.r.net_jpy);
  return rows.slice(0, limit);
}

function tradesToday(m = mode()) {
  const d = dayJST(Date.now());
  return App.ledger[m].filter((t) => dayJST(t.ts) === d);
}

function renderDashboard() {
  const el = $('#page-dashboard');
  const L = App.last;
  const T = tradesToday();
  const wins = T.filter((t) => t.status === 'success').length;
  const reverts = T.filter((t) => t.status === 'revert').length;
  const losses = T.filter((t) => t.status === 'loss').length;
  const pnl = sum(T, (t) => t.net_jpy);
  const best = bestRoutes(1)[0];
  const S = App.session;
  const ledger = App.ledger[mode()];

  const intro = App.introClosed ? '' : `
    <div class="card intro">
      <div class="row-between"><h3>このプロトタイプについて</h3><button class="btn small" data-act="close-intro">閉じる</button></div>
      <p>Arbitrum と Base の主要DEX（Uniswap・PancakeSwap・SushiSwap・Camelot・Aerodrome）の価格を、各DEXの見積もりコントラクトから<b>実際の注文サイズで</b>直接取得し、手数料・価格インパクト・ガス代を差し引いた「実際に残る純利益」で売買の可否を判定しています。</p>
      <div class="cols">
        <div class="col"><b>実データ</b>DEXの見積もり（オンチェーン）、ガス代・L1手数料、Binance / OKX の板、USD/JPY。数秒ごとに更新されます。</div>
        <div class="col"><b>ペーパー執行</b>資金は動きません。実行と判定した機会は、数百ミリ秒後に両レッグを実際に再見積もりし、本番の取引と同じ条件（最低受取額・利益ガード）で成功／Revertを判定します。</div>
        <div class="col"><b>見方</b>多くの機会が「見送り」になるのが正常です。手数料を上回る価格差は他のBotにすぐ解消されるため、それを数字で見極めて損をしない判定こそがこのツールの役割です。「検証モード」で実行の流れも確認できます。</div>
      </div>
    </div>`;

  el.innerHTML = `${intro}
    <div class="kpis">
      <div class="card kpi"><div class="label">本日の純損益（ペーパー）</div>
        <div class="value ${cls(pnl)}">${yen(pnl, true)}</div>
        <div class="foot">成功 ${wins} ・ Revert ${reverts}${losses ? ` ・ 損失 ${losses}` : ''}</div></div>
      <div class="card kpi"><div class="label">本日の約定件数</div>
        <div class="value">${T.length}</div>
        <div class="foot">${T.length ? `勝率 ${((wins / T.length) * 100).toFixed(1)}%` : 'まだ約定はありません'}</div></div>
      <div class="card kpi"><div class="label">実行条件を満たした機会</div>
        <div class="value">${S.candidates.toLocaleString()}</div>
        <div class="foot">評価ルート累計 ${S.routes.toLocaleString()}</div></div>
      <div class="card kpi"><div class="label">直近スキャンの最良機会</div>
        <div class="value ${best ? cls(best.r.net_jpy) : ''}">${best ? yen(best.r.net_jpy, true) : '—'}</div>
        <div class="foot">${best ? `${esc(best.p.pair)} · ${esc(chainLabel(best.p.chain))} · ${stratLabel(best.r.strategy)}` : '取得中…'}</div></div>
      <div class="card kpi"><div class="label">スキャン</div>
        <div class="value">${S.scans ? Math.round(S.msSum / S.scans).toLocaleString() : '—'}<span class="muted" style="font-size:14px"> ms</span></div>
        <div class="foot">${S.scans}回 · 見積もり${L ? L.stats.quotes : '—'}件／回</div></div>
    </div>

    <div class="split-2">
      <div class="card">
        <div class="card-head"><h3>累計純損益の推移</h3><span class="note">ガス・手数料控除後 ／ ${mode() === 'scenario' ? '検証モード（模擬）' : 'ペーパー執行'}</span></div>
        ${ledger.length ? '<div id="pnl-chart"></div>' : `<div class="empty">まだ約定はありません。<br>現在の市場では、手数料とガス代を上回る価格差はほとんど発生していません（右下「見送り理由の内訳」を参照）。<br>${mode() === 'live' ? '<button class="btn" style="margin-top:12px" data-act="mode-scenario">検証モードで実行の流れを確認する</button>' : '検証モードでは、模擬ショックが発生すると実行されます。しばらくお待ちください。'}</div>`}
      </div>
      <div class="card">
        <div class="card-head"><h3>戦略ごとの状況</h3><span class="note">本日の損益</span></div>
        ${renderStrategies()}
      </div>
    </div>

    <div class="split-eq">
      <div class="card">
        <div class="card-head"><h3>直近の約定</h3><a href="#trades" class="note">すべて表示 →</a></div>
        ${renderTradeTable(ledger.slice(0, 6), true)}
      </div>
      <div class="card">
        <div class="card-head"><h3>見送り理由の内訳</h3><span class="note">表示開始から ${S.scans}スキャン</span></div>
        ${renderReasons()}
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3>利益に最も近い機会 TOP5</h3><span class="note">直近スキャン ・ 純利益＝価格差 − DEX手数料 − 価格インパクト − ガス（− CEX手数料）</span></div>
      ${renderNearMiss()}
    </div>`;

  if (ledger.length) {
    const pts = [];
    let acc = 0;
    const asc = ledger.slice().reverse();
    pts.push({ x: asc[0].ts - 1000, y: 0 });
    for (const t of asc) { acc += t.net_jpy; pts.push({ x: t.ts, y: acc, c: t.status === 'success' ? '#2fcf8e' : '#ff6170' }); }
    lineChart($('#pnl-chart'), pts, { height: 250, yFmt: (v) => yen(v), dots: pts.length < 80, color: acc >= 0 ? '#5b8cff' : '#ff6170' });
  }
}

function renderStrategies() {
  const L = App.last;
  const st = App.state[mode()] || {};
  const T = tradesToday();
  const defs = [
    ['dex_dex', 'arbitrum', 'DEX間 アトミック裁定', 'Arbitrum'],
    ['dex_dex', 'base', 'DEX間 アトミック裁定', 'Base'],
    ['cex_dex', null, 'CEX⇄DEX ヘッジ型', 'Binance / OKX'],
  ];
  return defs.map(([s, chain, name, sub]) => {
    const enabled = App.settings.strategies[s] && (!chain || App.settings.chains.includes(chain));
    let routes = [];
    if (L) for (const p of L.pairs) if (!chain || p.chain === chain) for (const r of p.routes) if (r.strategy === s) routes.push(r);
    const best = routes.length ? Math.max(...routes.map((r) => r.net_jpy)) : null;
    const tt = T.filter((t) => t.strategy === s && (!chain || t.chain === chain));
    const pnl = sum(tt, (t) => t.net_jpy);
    const chip = !enabled ? '<span class="st skip">無効</span>' : st.halted ? '<span class="st revert">停止中</span>' : '<span class="st success">稼働中</span>';
    return `<div class="list-row">
      <div class="row-between"><div class="strat-name">${name} <span class="dim">／ ${sub}</span></div>${chip}</div>
      <div class="row-between"><span class="reason">${enabled ? `監視 ${routes.length}ペア ・ 直近の最良 <span class="mono ${best != null ? cls(best) : ''}">${best == null ? '—' : yen(best, true)}</span>` : '戦略設定で無効化されています'}</span>
        <span class="mono ${cls(pnl)}">${yen(pnl, true)}<span class="reason"> ／ ${tt.length}件</span></span></div>
    </div>`;
  }).join('');
}

function renderReasons() {
  const entries = Object.entries(App.session.reasons).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return '<div class="empty">スキャン待ち…</div>';
  const total = sum(entries, (e) => e[1]);
  const color = (k) => (k.startsWith('実行') ? 'green' : k.includes('閾値') || k.includes('同時実行') ? '' : k.includes('流動性') ? 'amber' : 'red');
  return `<div class="stack">${entries.slice(0, 7).map(([k, n]) => `
    <div><div class="row-between" style="font-size:13px;margin-bottom:6px"><span>${esc(k)}</span><span class="mono muted">${n.toLocaleString()}（${((n / total) * 100).toFixed(1)}%）</span></div>
    <div class="meter ${color(k)}"><span style="width:${Math.max(1.5, (n / total) * 100)}%"></span></div></div>`).join('')}</div>`;
}

function renderNearMiss() {
  const rows = bestRoutes(5);
  if (!rows.length) return '<div class="empty">スキャン待ち…</div>';
  return `<div class="table-wrap"><table class="rt near"><thead><tr><th>ペア</th><th>戦略</th><th>ルート（買い → 売り）</th><th class="num">価格差</th><th class="num">手数料+インパクト</th><th class="num">ガス</th><th class="num">純利益</th><th>判定</th></tr></thead><tbody>
    ${rows.map(({ p, r }) => `<tr class="clickable" data-goto="${esc(routeKey(p.chain, p.pair, r.strategy))}">
      <td class="c-pair"><span class="pair-name">${esc(p.pair)}</span> ${chainTag(p.chain)}</td><td class="c-strat">${stratTag(r.strategy)}</td>
      <td class="c-route">${esc(r.buy.label)} → ${esc(r.sell.label)}</td>
      <td class="num mono c-gross" data-label="価格差">${bps(r.gross_spread_bps)}</td><td class="num mono c-fee" data-label="手数料+影響">${bps(r.lp_fee_bps + r.impact_bps)}</td>
      <td class="num mono c-gas" data-label="ガス">${yen(r.gas_usd * fxRate())}</td><td class="num mono c-net ${cls(r.net_jpy)}">${yen(r.net_jpy, true)}</td>
      <td class="c-judge">${decisionChip(r)}</td></tr>`).join('')}</tbody></table></div>`;
}

function decisionChip(r, withReason = true) {
  const [label, c] = DECISION[r.decision] || ['—', 'skip'];
  return `<span class="status"><span class="st ${c}">${label}</span>${r.simulated ? '<span class="st sim">模擬</span>' : ''}</span>${withReason ? `<div class="reason">${esc(r.reason)}</div>` : ''}`;
}

function statusChip(t) {
  const [label, c] = STATUS[t.status] || [t.status, 'skip'];
  return `<span class="status"><span class="st ${c}">${label}</span>${t.simulated ? '<span class="st sim">模擬</span>' : ''}</span>`;
}

function renderTradeTable(rows, compact) {
  if (!rows.length) return '<div class="empty">約定はまだありません。</div>';
  if (compact) {
    return `<div class="table-wrap"><table class="rt recent"><thead><tr><th>時刻</th><th>ペア</th><th>ルート</th><th class="num">純損益</th><th>状態</th></tr></thead><tbody>
      ${rows.map((t) => `<tr title="${esc(t.reason)}"><td class="mono c-time">${tJST(t.ts)}</td><td class="c-pair"><span class="pair-name">${esc(t.pair)}</span> ${chainTag(t.chain)}</td>
      <td class="reason c-route" style="color:#c3cce0">${esc(t.route)}</td><td class="num mono c-net ${cls(t.net_jpy)}">${yen(t.net_jpy, true)}</td><td class="c-status">${statusChip(t)}</td></tr>`).join('')}
      </tbody></table></div>`;
  }
  return '';
}

// ====================================================================== monitor
function monitorRows() {
  const L = App.last;
  if (!L) return [];
  const f = App.filters;
  const order = { execute: 0, candidate: 0, watch: 1, skip: 2 };
  const rows = [];
  for (const p of L.pairs) {
    if (f.monChain !== 'all' && p.chain !== f.monChain) continue;
    for (const r of p.routes) {
      if (f.monStrat !== 'all' && r.strategy !== f.monStrat) continue;
      rows.push({ p, r, key: routeKey(p.chain, p.pair, r.strategy) });
    }
  }
  rows.sort((a, b) => (order[a.r.decision] - order[b.r.decision]) || (b.r.net_jpy - a.r.net_jpy));
  return rows;
}

function renderMonitor() {
  const el = $('#page-monitor');
  const L = App.last;
  if (!L) { el.innerHTML = '<div class="card"><div class="empty">最初のスキャンを待っています…</div></div>'; return; }
  const rows = monitorRows();
  const mobile = isMobile();
  if (!rows.find((x) => x.key === App.selected)) App.selected = mobile ? null : (rows[0] ? rows[0].key : null);
  const sel = rows.find((x) => x.key === App.selected);
  const f = App.filters;
  const flagged = rows.filter((x) => x.r.decision !== 'skip').length;
  const tm = L.timings;
  const leg = (side, x) => `<div class="leg"><span class="side ${side}">${side === 'buy' ? '買' : '売'}</span><span class="lname">${esc(x.label)}</span><span class="px">${px(x.px)}</span></div>`;
  el.innerHTML = `
    <div class="kpis k6">
      <div class="card kpi"><div class="label">監視ペア</div><div class="value">${L.stats.pairs}</div><div class="foot">${Object.keys(L.chains).map(chainLabel).join(' ・ ')}</div></div>
      <div class="card kpi"><div class="label">監視プール</div><div class="value">${L.stats.pools}</div><div class="foot">DEX ${App.settings.venues.length}種・手数料階層別</div></div>
      <div class="card kpi"><div class="label">見積もり／スキャン</div><div class="value">${L.stats.quotes}</div><div class="foot">実ロットでオンチェーン見積もり</div></div>
      <div class="card kpi"><div class="label">評価ルート</div><div class="value">${L.stats.routes}</div><div class="foot">買い×売りの全組み合わせ</div></div>
      <div class="card kpi"><div class="label">検知・実行対象</div><div class="value ${flagged ? 'pos' : ''}">${flagged}</div><div class="foot">表示中 ${rows.length}行のうち</div></div>
      <div class="card kpi"><div class="label">スキャン所要</div><div class="value">${tm.total_ms.toLocaleString()}<span class="muted" style="font-size:14px"> ms</span></div><div class="foot">見積もり ${tm.quotes_ms}ms・板 ${tm.market_ms}ms</div></div>
    </div>
    <div id="mon-detail">${mobile ? '' : renderMonitorDetail(sel)}</div>
    <div class="toolbar">
      <div class="seg">
        ${[['all', 'すべて'], ...CHAINS].map(([k, l]) => `<button class="btn ${f.monChain === k ? 'on' : ''}" data-f="monChain" data-v="${k}">${l}</button>`).join('')}
        <span style="width:8px"></span>
        ${[['all', '全戦略'], ['dex_dex', 'DEX⇄DEX'], ['cex_dex', 'CEX⇄DEX']].map(([k, l]) => `<button class="btn ${f.monStrat === k ? 'on' : ''}" data-f="monStrat" data-v="${k}">${l}</button>`).join('')}
      </div>
      <div class="seg info"><span class="chip">ロット ${yen(App.settings.lot_jpy)}</span><span class="chip">最小純利益 ${yen(App.settings.min_net_profit_jpy)}</span><span class="chip">更新間隔 ${App.settings.interval_sec}秒</span></div>
    </div>
    <div class="reason mobile-only">各行をタップすると、損益の内訳とプールごとの価格を表示します（ロット ${yen(App.settings.lot_jpy)}・最小純利益 ${yen(App.settings.min_net_profit_jpy)}）</div>
    <div class="card list-card">
      <div class="table-wrap"><table class="mon rt"><thead><tr>
        <th>ペア</th><th>ルート（安く買って → 高く売る）</th>
        <th class="num" title="手数料を払う前の、両プール間の価格差">価格差</th>
        <th class="num" title="DEX手数料＋価格インパクト（往復）">手数料+影響</th>
        <th class="num">ガス</th><th class="num">純利益</th><th>判定</th></tr></thead><tbody>
        ${rows.map(({ p, r, key }) => `<tr class="clickable ${key === App.selected ? 'selected' : ''}" data-sel="${esc(key)}">
          <td class="c-pair"><div class="pair-name">${esc(p.pair)}</div><div class="tags">${chainTag(p.chain)}${stratTag(r.strategy)}</div></td>
          <td class="route c-route">${leg('buy', r.buy)}${leg('sell', r.sell)}</td>
          <td class="num mono c-gross ${r.gross_spread_bps > 0 ? '' : 'muted'}" data-label="価格差">${bps(r.gross_spread_bps)}</td>
          <td class="num mono muted c-fee" data-label="手数料+影響">${bps(r.lp_fee_bps + r.impact_bps)}</td>
          <td class="num mono c-gas" data-label="ガス">${yen(r.gas_usd * fxRate())}</td>
          <td class="num mono c-net ${cls(r.net_jpy)}"><b>${yen(r.net_jpy, true)}</b></td>
          <td class="judge c-judge">${decisionChip(r)}</td></tr>${mobile && key === App.selected ? `<tr class="detail-row"><td colspan="7">${renderMonitorDetail(sel)}</td></tr>` : ''}`).join('') || '<tr><td colspan="7"><div class="empty">該当する行がありません</div></td></tr>'}
      </tbody></table></div>
    </div>`;
  if (sel) {
    const h = App.history[sel.key] || [];
    const thr = (App.settings.min_net_profit_jpy / fxRate() / sel.p.lot_usd) * 1e4;
    lineChart($('#hist-chart'), h.map((x) => ({ x: x.t, y: x.bps })), {
      height: 190, padL: 54, yFmt: (v) => `${+v.toFixed(1)}bps`, area: false, color: '#5b8cff', dots: h.length < 40,
      refs: [{ y: thr, color: '#2fcf8e', label: `実行ライン ${yen(App.settings.min_net_profit_jpy)}` }],
    });
  }
}

function renderMonitorDetail(sel) {
  if (!sel) return '<div class="card"><div class="empty">行を選択すると詳細を表示します</div></div>';
  const { p, r } = sel;
  const fx = fxRate();
  const lotJ = p.lot_usd * fx;
  const items = [
    ['価格差（手数料前）', (r.gross_spread_bps / 1e4) * lotJ],
    [r.strategy === 'cex_dex' ? 'DEX手数料' : 'DEX手数料（2回分）', (-r.lp_fee_bps / 1e4) * lotJ],
    ['価格インパクト', (-r.impact_bps / 1e4) * lotJ],
  ];
  if (r.strategy === 'cex_dex') {
    items.push(['CEX手数料', -r.cex_fee_usd * fx]);
    items.push(['在庫移動コスト', -r.rebalance_usd * fx]);
  }
  items.push(['ガス代（L2+L1）', -r.gas_usd * fx]);
  let acc = 0;
  const steps = items.map(([l, v]) => { const s = { l, from: acc, to: acc + v, v }; acc += v; return s; });
  const net = r.net_jpy;
  const lo = Math.min(0, ...steps.map((s) => Math.min(s.from, s.to)), net);
  const hi = Math.max(0, ...steps.map((s) => Math.max(s.from, s.to)), net);
  const span = hi - lo || 1;
  const P = (v) => ((v - lo) / span) * 100;
  const wf = steps.map((s) => `<div class="wf-row"><span class="muted">${esc(s.l)}</span>
      <div class="wf-track"><div class="wf-zero" style="left:${P(0)}%"></div><div class="wf-bar ${s.v >= 0 ? 'plus' : 'minus'}" style="left:${P(Math.min(s.from, s.to))}%;width:${Math.max(0.6, Math.abs(P(s.to) - P(s.from)))}%"></div></div>
      <span class="num mono ${cls(s.v)}">${yen(s.v, true)}</span></div>`).join('')
    + `<div class="wf-row total"><b>純利益</b><div class="wf-track"><div class="wf-zero" style="left:${P(0)}%"></div><div class="wf-bar ${net >= 0 ? 'total-pos' : 'total-neg'}" style="left:${P(Math.min(0, net))}%;width:${Math.max(0.6, Math.abs(P(net) - P(0)))}%"></div></div>
      <b class="num mono ${cls(net)}">${yen(net, true)}</b></div>`;

  // price ladder: every pool's effective buy (ask) / sell (bid) price around the mid
  const mid = p.mid;
  const pools = p.pools.filter((q) => q.buy_px || q.sell_px);
  let ladder = '<div class="empty">プール価格を取得できませんでした</div>';
  if (mid && pools.length) {
    const off = (v) => (v ? (v / mid - 1) * 1e4 : null);
    const all = [];
    pools.forEach((q) => { [off(q.buy_px), off(q.sell_px)].forEach((x) => { if (x != null) all.push(Math.abs(x)); }); });
    const cexSide = r.strategy === 'cex_dex' ? (r.direction === 'dex_to_cex' ? r.sell : r.buy) : null;
    if (cexSide) all.push(Math.abs(off(cexSide.px)));
    const R = Math.max(5, ...all) * 1.15;
    const X = (b) => 50 + (b / R) * 50;
    ladder = `<div class="ladder">${pools.map((q) => {
      const b = off(q.sell_px); const a = off(q.buy_px);
      const isB = r.buy.pool_id === q.pool_id; const isS = r.sell.pool_id === q.pool_id;
      return `<div class="ladder-row ${isB ? 'best-buy' : ''} ${isS ? 'best-sell' : ''}"><span class="lab" title="${esc(q.label)}">${isB ? '買 ' : isS ? '売 ' : ''}${esc(q.label)}</span>
        <div class="ladder-track"><div class="mid" style="left:50%"></div>
          ${a != null && b != null ? `<div class="band" style="left:${X(Math.min(a, b))}%;width:${Math.abs(X(a) - X(b))}%"></div>` : ''}
          ${b != null ? `<div class="bid" style="left:calc(${X(b)}% - 1px)" title="売れる価格 ${px(q.sell_px)}（${b.toFixed(1)}bps）"></div>` : ''}
          ${a != null ? `<div class="ask" style="left:calc(${X(a)}% - 1px)" title="買える価格 ${px(q.buy_px)}（${a.toFixed(1)}bps）"></div>` : ''}
        </div></div>`;
    }).join('')}${cexSide ? `<div class="ladder-row ${r.direction === 'dex_to_cex' ? 'best-sell' : 'best-buy'}"><span class="lab">${r.direction === 'dex_to_cex' ? '売 ' : '買 '}${esc(cexSide.label)}</span>
        <div class="ladder-track"><div class="mid" style="left:50%"></div><div class="cex" style="left:calc(${X(off(cexSide.px))}% - 1px)" title="${esc(cexSide.label)} ${px(cexSide.px)}"></div></div></div>` : ''}
      <div class="ladder-axis"><span>−${R.toFixed(0)}bps</span><span>中値 ${px(mid)}</span><span>+${R.toFixed(0)}bps</span></div></div>`;
  }

  const poolRows = p.pools.map((q) => `<tr><td class="c-label">${esc(q.label)}</td><td class="num mono c-buy" data-label="買える価格">${px(q.buy_px)}</td><td class="num mono c-sell" data-label="売れる価格">${px(q.sell_px)}</td>
    <td class="num mono c-fee" data-label="手数料bps">${q.fee_bps != null ? q.fee_bps.toFixed(q.fee_bps < 1 ? 2 : 1) : '—'}</td><td class="num mono c-imp" data-label="推定インパクトbps">${q.impact_bps != null ? q.impact_bps.toFixed(1) : '—'}</td>
    <td class="num mono c-gasu" data-label="スワップgas">${q.gas ? q.gas.toLocaleString() : '—'}</td></tr>`).join('');

  return `<div class="card">
    <div class="detail-head">
      <div><span class="pair-name" style="font-size:17px">${esc(p.pair)}</span> ${chainTag(p.chain)} ${stratTag(r.strategy)}
        <span class="reason" style="margin-left:8px">ロット ${yen(lotJ)}（${usdFmt(p.lot_usd)}）・ ${r.routes_evaluated || '—'}ルートを比較した最良ルート ・ ブロック #${p.block ? p.block.toLocaleString() : '—'}</span></div>
      <div>${decisionChip(r, false)}</div>
    </div>
    <div class="detail-grid">
      <div><div class="sub-h">損益の内訳</div><div class="wf">${wf}</div><div class="reason" style="margin-top:10px">判定：${esc(r.reason)}</div></div>
      <div><div class="row-between sub-h"><span>プールごとの実効価格</span>
          <span class="legend"><span><i style="background:var(--red)"></i>買える価格</span><span><i style="background:var(--green)"></i>売れる価格</span>${r.strategy === 'cex_dex' ? '<span><i style="background:var(--violet)"></i>CEX</span>' : ''}</span></div>
        ${ladder}
        <div class="reason" style="margin-top:10px">手数料・価格インパクト込みの価格です。どこかの<span class="pos">緑</span>が別のプールの<span class="neg">赤</span>より右にあれば、手数料を払っても価格差が残っています。</div></div>
      <div><div class="sub-h">このルートの純利益の推移（表示開始から）</div><div id="hist-chart"></div></div>
    </div>
    <details class="pools"><summary>プール別の見積もり（${p.pools.length}プール）</summary>
      <div class="table-wrap"><table class="rt pooltbl"><thead><tr><th>プール</th><th class="num">買える価格</th><th class="num">売れる価格</th><th class="num">手数料bps</th><th class="num">推定インパクトbps</th><th class="num">スワップgas</th></tr></thead><tbody>${poolRows}</tbody></table></div>
    </details>
  </div>`;
}

// ====================================================================== trades
function filteredTrades() {
  const f = App.filters;
  const now = Date.now();
  const today = dayJST(now);
  return App.ledger[mode()].filter((t) => {
    if (f.trPeriod === 'today' && dayJST(t.ts) !== today) return false;
    if (f.trPeriod === '7d' && now - t.ts > 7 * 86400e3) return false;
    if (f.trStrat !== 'all' && t.strategy !== f.trStrat) return false;
    if (f.trStatus !== 'all' && t.status !== f.trStatus) return false;
    if (f.trData === 'real' && t.simulated) return false;
    if (f.trData === 'sim' && !t.simulated) return false;
    return true;
  });
}

function renderTrades() {
  const el = $('#page-trades');
  const rows = filteredTrades();
  const f = App.filters;
  const ok = rows.filter((t) => t.status === 'success').length;
  const rv = rows.filter((t) => t.status === 'revert').length;
  const ls = rows.filter((t) => t.status === 'loss').length;
  const net = sum(rows, (t) => t.net_jpy);
  const gas = sum(rows, (t) => t.gas_usd * (t.fx || fxRate()));
  const gross = net + gas;
  const lat = rows.length ? sum(rows, (t) => t.latency_ms) / rows.length : null;
  const fills = rows.filter((t) => t.status !== 'revert');
  const slip = fills.length ? sum(fills, (t) => t.slippage_bps) / fills.length : null;
  const seg = (key, opts) => opts.map(([k, l]) => `<button class="btn ${f[key] === k ? 'on' : ''}" data-f="${key}" data-v="${k}">${l}</button>`).join('');
  el.innerHTML = `
    <div class="kpis k6">
      <div class="card kpi"><div class="label">対象期間</div><div class="value small">${{ today: '本日', '7d': '直近7日', all: '全期間' }[f.trPeriod]}</div><div class="foot">${mode() === 'scenario' ? '検証モードの履歴' : '通常モードの履歴'}</div></div>
      <div class="card kpi"><div class="label">約定件数</div><div class="value">${rows.length}</div><div class="foot">成功 ${ok} ・ Revert ${rv}${ls ? ` ・ 損失 ${ls}` : ''}</div></div>
      <div class="card kpi"><div class="label">総利益（ガス控除前）</div><div class="value ${cls(gross)}">${yen(gross, true)}</div><div class="foot">DEX手数料・インパクトは控除済み</div></div>
      <div class="card kpi"><div class="label">ガス合計</div><div class="value">${yen(-gas)}</div><div class="foot">Revert時のガスも含む</div></div>
      <div class="card kpi"><div class="label">純損益</div><div class="value ${cls(net)}">${yen(net, true)}</div><div class="foot">${rows.length ? `1件あたり ${yen(net / rows.length, true)}` : '—'}</div></div>
      <div class="card kpi"><div class="label">検知 → 約定判定</div><div class="value">${lat == null ? '—' : Math.round(lat)}<span class="muted" style="font-size:14px"> ms</span></div><div class="foot">平均スリッページ ${slip == null ? '—' : bps(slip)}</div></div>
    </div>
    <div class="toolbar">
      <div class="seg">${seg('trPeriod', [['today', '本日'], ['7d', '7日'], ['all', '全期間']])}<span style="width:8px"></span>
        ${seg('trStrat', [['all', '全戦略'], ['dex_dex', 'DEX⇄DEX'], ['cex_dex', 'CEX⇄DEX']])}<span style="width:8px"></span>
        ${seg('trStatus', [['all', '全状態'], ['success', '成功'], ['revert', 'Revert'], ['loss', '損失']])}<span style="width:8px"></span>
        ${seg('trData', [['all', '全データ'], ['real', '実データ'], ['sim', '模擬']])}</div>
      <div class="seg"><button class="btn" data-act="csv">CSV出力</button><button class="btn danger" data-act="clear-ledger">履歴を消去</button></div>
    </div>
    <div class="card ${rows.length ? 'list-card' : ''}">
      ${rows.length ? `<div class="table-wrap"><table class="rt trades"><thead><tr><th>時刻</th><th>ペア</th><th>戦略</th><th>ルート</th><th class="num">ロット</th><th class="num">見込み</th><th class="num">ガス</th><th class="num">スリッページ</th><th class="num">検知→約定</th><th class="num">純損益</th><th>状態</th><th>ブロック</th></tr></thead><tbody>
        ${rows.slice(0, 300).map((t) => `<tr>
          <td class="mono c-time">${tJST(t.ts, f.trPeriod !== 'today')}</td>
          <td class="c-pair"><div class="pair-name">${esc(t.pair)}</div>${chainTag(t.chain)}</td>
          <td class="c-strat">${stratTag(t.strategy)}</td>
          <td class="c-route">${esc(t.route)}<div class="reason">${esc(t.reason)}</div></td>
          <td class="num mono c-lot" data-label="ロット">${yen(t.lot_usd * (t.fx || fxRate()))}</td>
          <td class="num mono c-exp ${cls(t.expected_net_usd)}" data-label="見込み">${yen(t.expected_net_usd * (t.fx || fxRate()), true)}</td>
          <td class="num mono c-gas" data-label="ガス">${yen(-t.gas_usd * (t.fx || fxRate()))}</td>
          <td class="num mono c-slip" data-label="スリッページ">${t.status === 'revert' ? '—' : bps(t.slippage_bps)}</td>
          <td class="num mono c-lat" data-label="検知→約定">${t.latency_ms}ms</td>
          <td class="num mono c-net ${cls(t.net_jpy)}">${yen(t.net_jpy, true)}</td>
          <td class="c-status">${statusChip(t)}</td>
          <td class="mono dim c-block" data-label="ブロック">${t.block ? `#${t.block}` : '—'}</td></tr>`).join('')}
        </tbody></table></div>${rows.length > 300 ? `<div class="reason" style="margin-top:10px">最新300件を表示しています（CSVには全${rows.length}件が含まれます）</div>` : ''}`
      : `<div class="empty">条件に一致する約定はありません。${mode() === 'live' ? '<br>現在の市場で実行条件を満たす機会が出ると、ここに記録されます。' : ''}</div>`}
    </div>`;
}

function exportCSV() {
  const rows = filteredTrades();
  const head = ['日時(JST)', 'モード', 'データ', 'チェーン', 'ペア', '戦略', 'ルート', 'ロット(円)', '見込み純利益(円)', '純損益(円)', 'ガス(円)', 'スリッページ(bps)', '検知→約定(ms)', '状態', '理由', 'ブロック'];
  const q = (v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`;
  const lines = [head.map(q).join(',')];
  for (const t of rows) {
    const r = t.fx || fxRate();
    lines.push([tJST(t.ts, true), t.mode || mode(), t.simulated ? '模擬' : '実データ', chainLabel(t.chain), t.pair, stratLabel(t.strategy), t.route,
      Math.round(t.lot_usd * r), (t.expected_net_usd * r).toFixed(1), t.net_jpy.toFixed(1), (t.gas_usd * r).toFixed(2),
      t.slippage_bps.toFixed(2), t.latency_ms, (STATUS[t.status] || [t.status])[0], t.reason, t.block || ''].map(q).join(','));
  }
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `arbiscope_trades_${dayJST(Date.now())}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

// ====================================================================== risk
function renderRisk() {
  const el = $('#page-risk');
  const L = App.last;
  const st = App.state[mode()] || { daily_pnl_usd: 0, consecutive_reverts: 0, trades_today: 0, reverts_today: 0 };
  const fx = fxRate();
  const s = App.settings;
  const lossJ = Math.max(0, -(st.daily_pnl_usd || 0) * fx);
  const lossPct = Math.min(100, (lossJ / s.daily_loss_limit_jpy) * 100);
  const revPct = Math.min(100, ((st.consecutive_reverts || 0) / s.max_consecutive_reverts) * 100);

  let conn = '<div class="empty">接続情報を取得中…</div>';
  if (L) {
    const byChain = {};
    for (const r of L.health.rpc) (byChain[r.chain] = byChain[r.chain] || []).push(r);
    const now = Date.now() / 1000;
    conn = Object.entries(byChain).map(([chain, list]) => {
      const usedHost = L.chains[chain] && L.chains[chain].rpc_host;
      return `<div style="margin-bottom:8px"><div class="muted" style="font-size:12px;margin:6px 0 2px">${esc(chainLabel(chain))} RPC（自動切替）</div>${list.map((r) => {
        const state = r.cooling_down ? ['warn', 'クールダウン'] : r.host === usedHost ? ['ok', '使用中'] : ['idle', '待機'];
        const w = r.latency_ms ? Math.min(100, (r.latency_ms / 1000) * 100) : 0;
        return `<div class="conn-row"><div class="row-between"><span class="name">${esc(r.host)}</span><span class="pill ${state[0]}">${state[1]}</span></div>
          <div class="row-between"><div class="meter ${r.latency_ms > 700 ? 'amber' : ''}" style="flex:1"><span style="width:${w}%"></span></div>
          <span class="meta">${r.latency_ms != null ? `${r.latency_ms}ms` : '—'} ・ 成功${r.ok} / 失敗${r.errors}</span></div>
          ${r.last_error && r.errors ? `<div class="reason" style="color:#d79aa2">${esc(r.last_error)}</div>` : ''}</div>`;
      }).join('')}</div>`;
    }).join('') + `<div class="muted" style="font-size:12px;margin:10px 0 2px">取引所API・為替</div>${L.health.cex.map((c) => `
      <div class="conn-row"><div class="row-between"><span class="name">${esc({ binance: 'Binance（板・参照価格）', okx: 'OKX（板・予備）', fx: 'USD/JPY 為替レート' }[c.source] || c.source)}</span>
      <span class="pill ${c.healthy ? 'ok' : 'bad'}">${c.healthy ? '正常' : 'エラー'}</span></div>
      <span class="meta">${c.latency_ms != null ? `${c.latency_ms}ms ・ ` : ''}成功${c.ok} / 失敗${c.errors}</span>
      ${!c.healthy && c.last_error ? `<div class="reason" style="color:#d79aa2">${esc(c.last_error)}</div>` : ''}</div>`).join('')}
      <div class="reason" style="margin-top:10px">失敗したRPCは30秒間クールダウンし、次に応答の良いエンドポイントへ自動で切り替わります。</div>`;
  }

  const safety = [
    ['アトミック実行（DEX⇄DEX）', '買いと売りを1つのトランザクションで実行。どちらかが失敗すると全体が取り消されるため、片側だけ約定するリスクがありません。', 'proto', 'ペーパー執行で同条件を再現'],
    ['最低受取額・利益ガード', '想定より不利な価格になった場合や、往復で損失になる場合はコントラクト内で自動的に取り消し（Revert）。損失はガス代のみ。', 'proto', '有効'],
    ['実行直前の再見積もり', '検知から数百ms後に両レッグを再見積もりし、価格が先に動いていないか確認。', 'proto', '有効'],
    ['日次損失上限・連続Revertで自動停止', `日次損失 ${yen(s.daily_loss_limit_jpy)}、Revert ${s.max_consecutive_reverts}回連続で自動停止。`, 'proto', '有効'],
    ['流動性・価格インパクトの上限', `インパクトが ${s.max_price_impact_bps}bps を超える薄いプールは対象外。`, 'proto', '有効'],
    ['RPCの自動切替', '各チェーン4系統のRPCを監視し、障害時は自動で切替。', 'proto', '有効'],
    ['プライベート送信', 'L2はシーケンサーへ直接送信、Ethereumは Flashbots Protect 等で一般のメンプールに出さずに送信（先回り対策）。', 'prod', '本番版で実装'],
    ['鍵管理', '秘密鍵は運用サーバーの環境変数／KMSで管理し、Bot専用ウォレットには必要最小限の資金のみ。', 'prod', '本番版で実装'],
  ];

  el.innerHTML = `
    <div class="split-3">
      <div class="card risk-conn"><div class="card-head"><h3>接続状態</h3><span class="note">レイテンシ・成功／失敗回数</span></div>${conn}</div>
      <div class="grid risk-mid">
        <div class="card"><div class="card-head"><h3>リスク上限と現在値</h3><span class="note">${mode() === 'scenario' ? '検証モード' : '通常モード'} ・ 毎日0時（JST）にリセット</span></div>
          <div class="stack">
            <div><div class="row-between" style="margin-bottom:6px"><span>本日の損失（上限 ${yen(s.daily_loss_limit_jpy)}）</span><span class="mono ${lossJ > 0 ? 'neg' : 'muted'}">${yen(-lossJ)}（${lossPct.toFixed(0)}%）</span></div>
              <div class="meter ${lossPct > 70 ? 'red' : lossPct > 40 ? 'amber' : 'green'}"><span style="width:${Math.max(1, lossPct)}%"></span></div></div>
            <div><div class="row-between" style="margin-bottom:6px"><span>連続Revert（上限 ${s.max_consecutive_reverts}回）</span><span class="mono">${st.consecutive_reverts || 0}回</span></div>
              <div class="meter ${revPct >= 80 ? 'red' : revPct >= 40 ? 'amber' : 'green'}"><span style="width:${Math.max(1, revPct)}%"></span></div></div>
            <div class="row-between"><span class="muted">本日の約定 ／ Revert</span><span class="mono">${st.trades_today || 0}件 ／ ${st.reverts_today || 0}件</span></div>
            <div class="row-between"><span class="muted">本日の純損益</span><span class="mono ${cls(st.daily_pnl_usd)}">${yen((st.daily_pnl_usd || 0) * fx, true)}</span></div>
            <div class="row-between"><span class="muted">1回あたりロット</span><span class="mono">${yen(s.lot_jpy)}</span></div>
            <div class="row-between"><span class="muted">1スキャンの同時実行上限</span><span class="mono">${s.max_executions_per_scan}件</span></div>
            <div class="row-between"><span class="muted">最大スリッページ（最低受取額）</span><span class="mono">${s.max_slippage_bps}bps</span></div>
          </div></div>
        <div class="card"><div class="card-head"><h3>安全設計</h3><span class="note">資金を守る仕組み</span></div>
          <div class="safety">${safety.map(([t, d, k, l]) => `<div class="safety-row"><div><div class="t">${esc(t)}</div><div class="d">${esc(d)}</div></div><span class="st ${k === 'proto' ? 'success' : 'skip'}">${esc(l)}</span></div>`).join('')}</div></div>
      </div>
      <div class="grid risk-side">
        <div class="card"><div class="card-head"><h3>緊急停止</h3></div>
          ${st.halted
    ? `<button class="kill resume" data-act="resume">実行を再開する</button><div class="reason" style="margin-top:10px">停止理由：${esc(st.halt_reason || '')}${st.halted_at ? `（${tJST(st.halted_at, true)}）` : ''}<br>監視と判定は継続しています。</div>`
    : '<button class="kill" data-act="halt">全戦略を今すぐ停止</button><div class="reason" style="margin-top:10px">押すと次のスキャンから新規の実行を止めます（監視は継続）。日次損失上限・連続Revertでも自動で停止します。</div>'}
        </div>
        <div class="card"><div class="card-head"><h3>アラート履歴</h3><button class="btn small" data-act="clear-alerts">クリア</button></div>
          <div class="alert-list">${App.alerts.length ? App.alerts.slice(0, 40).map((a) => `<div class="alert-row"><span class="t">${tJST(a.ts).slice(0, 5)}</span><span>${esc(a.message)}</span><span class="lv ${esc(a.level)}">${{ critical: '重要', warn: '警告', info: '情報', ok: '正常' }[a.level] || esc(a.level)}</span></div>`).join('') : '<div class="empty">アラートはありません</div>'}</div>
          <div class="reason" style="margin-top:10px">本番版では、重要なアラートと約定を Slack / Discord / Telegram に通知します（bot.py は Webhook 通知に対応済み）。</div>
        </div>
      </div>
    </div>`;
}

// ====================================================================== settings
function renderSettingsLive() {
  if (!App.draft) renderSettings();
}

function field(key, label, unit, hint, step = 1) {
  return `<div class="field"><label for="f-${key}">${label}</label><div class="inp"><input id="f-${key}" type="number" step="${step}" data-key="${key}" value="${esc(App.draft[key])}"><span class="unit">${unit}</span></div>${hint ? `<div class="hint">${hint}</div>` : ''}</div>`;
}

function renderSettings() {
  App.draft = JSON.parse(JSON.stringify(App.settings));
  const d = App.draft;
  const el = $('#page-settings');
  el.innerHTML = `
    <div class="split-set">
      <div class="card">
        <div class="form-sec"><h4>対象チェーン</h4>
          <div class="checks">${CHAINS.map(([k, l]) => `<label class="check ${d.chains.includes(k) ? 'on' : ''}"><input type="checkbox" data-list="chains" value="${k}" ${d.chains.includes(k) ? 'checked' : ''}>${l}</label>`).join('')}</div></div>
        <div class="form-sec"><h4>対象のDEX</h4><div class="help">チェーンごとに、流動性が十分なプールだけを登録しています（実際に見積もりを取って確認済み）。</div>
          <div class="checks">${VENUES.map(([k, l, c]) => `<label class="check ${d.venues.includes(k) ? 'on' : ''}" title="${c}"><input type="checkbox" data-list="venues" value="${k}" ${d.venues.includes(k) ? 'checked' : ''}>${l} <span class="dim" style="font-size:11px">${c}</span></label>`).join('')}</div></div>
        <div class="form-sec"><h4>戦略</h4>
          <div class="toggle-row"><div><div class="t">DEX⇄DEX アトミック裁定</div><div class="d">同じチェーン上の2つのDEX間で、買いと売りを1トランザクションで実行。在庫不要（フラッシュローン）、片側約定リスクなし。</div></div>
            <label class="switch"><input type="checkbox" data-strat="dex_dex" ${d.strategies.dex_dex ? 'checked' : ''}><span></span></label></div>
          <div class="toggle-row"><div><div class="t">CEX⇄DEX ヘッジ型</div><div class="d">DEXとBinance/OKXの価格差を利用。両側に在庫が必要で、非アトミックなためCEX側の価格変動リスクがあります。</div></div>
            <label class="switch"><input type="checkbox" data-strat="cex_dex" ${d.strategies.cex_dex ? 'checked' : ''}><span></span></label></div></div>
        <div class="form-sec"><h4>実行条件</h4>
          <div class="fields">
            ${field('lot_jpy', '1回あたりロット', '円', '大きいほど利益額は増えますが、価格インパクトも増えます。', 1000)}
            ${field('min_net_profit_jpy', '最小純利益（1回あたり）', '円', 'すべてのコストを引いた後の利益がこれ以上のときだけ実行。')}
            ${field('max_slippage_bps', '最大スリッページ', 'bps', '想定よりこれ以上不利なら取引ごと取り消し（1bps = 0.01%）。')}
            ${field('max_price_impact_bps', '価格インパクト上限', 'bps', '薄いプールを除外するための上限。')}
          </div></div>
        <div class="form-sec"><h4>リスク上限</h4>
          <div class="fields">
            ${field('daily_loss_limit_jpy', '日次損失上限', '円', '到達するとその日は自動停止（翌0時に解除）。', 100)}
            ${field('max_consecutive_reverts', '連続Revertの上限', '回', '連続で取り消しが起きたら自動停止（手動で再開）。')}
            ${field('max_executions_per_scan', '同時実行の上限', '件', '1回のスキャンで実行する最大件数。')}
            ${field('interval_sec', 'スキャン間隔', '秒', 'デモ環境の更新間隔。本番は新しいブロックごとに判定します。')}
          </div></div>
        <div class="form-sec"><h4>コスト</h4>
          <div class="toggle-row"><div><div class="t">フラッシュローンを利用（Balancer・手数料0%）</div><div class="d">DEX⇄DEX で手元資金なしに実行。ガスが約6万増えます。</div></div>
            <label class="switch"><input type="checkbox" data-bool="use_flashloan" ${d.use_flashloan ? 'checked' : ''}><span></span></label></div>
          <div class="fields">
            ${field('cex_taker_fee_bps', 'CEXテイカー手数料', 'bps', 'Binance現物の標準は10bps（0.1%）。')}
            ${field('cex_rebalance_bps', '在庫移動コスト', 'bps', 'CEXとチェーン間で資金を移す費用の按分。')}
          </div></div>
        <div class="form-sec last"><h4>モード</h4>
          <div class="toggle-row"><div><div class="t">検証モード（模擬の価格ショック）</div><div class="d">実データに大口注文のような価格変動を模擬的に加え、実行・Revert・自動停止の流れを確認します。損益は実績ではありません。</div></div>
            <label class="switch"><input type="checkbox" data-mode ${d.mode === 'scenario' ? 'checked' : ''}><span></span></label></div></div>
        <div class="actions mobile-only"><button class="btn" data-act="discard">変更を破棄</button><button class="btn primary" data-act="save">保存して反映</button></div>
      </div>
      <div class="card">
        <div class="card-head"><h3>config.json</h3><span class="note">設定内容のプレビュー</span></div>
        <pre class="code" id="cfg-preview"></pre>
        <div class="reason" style="margin-top:10px">同じ設定ファイルで、24時間稼働用の Python ランナーも動きます：<span class="mono" style="color:#c3cce0">python bot.py --config config.json</span></div>
        <div class="actions cfg-actions"><button class="btn" data-act="copy-cfg">コピー</button><button class="btn" data-act="reset-settings">初期値に戻す</button><button class="btn" data-act="discard">変更を破棄</button><button class="btn primary" data-act="save">保存して反映</button></div>
      </div>
    </div>`;
  updatePreview();
}

function configObject(s) {
  const o = JSON.parse(JSON.stringify(s));
  o.scan_interval_sec = o.interval_sec;
  delete o.interval_sec;
  return o;
}

function updatePreview() {
  const el = $('#cfg-preview');
  if (!el || !App.draft) return;
  const json = esc(JSON.stringify(configObject(App.draft), null, 2));
  el.innerHTML = json
    .replace(/&quot;(.*?)&quot;(\s*:)?/g, (m, str, colon) => (colon ? `<span class="k">&quot;${str}&quot;</span>${colon}` : `<span class="s">&quot;${str}&quot;</span>`))
    .replace(/(:\s)(-?\d+(?:\.\d+)?|true|false)/g, '$1<span class="n">$2</span>');
}

function readDraftFromForm() {
  const d = App.draft;
  $$('#page-settings input[data-key]').forEach((i) => { const v = parseFloat(i.value); if (isFinite(v)) d[i.dataset.key] = v; });
  d.chains = $$('#page-settings input[data-list="chains"]:checked').map((i) => i.value);
  d.venues = $$('#page-settings input[data-list="venues"]:checked').map((i) => i.value);
  $$('#page-settings input[data-strat]').forEach((i) => { d.strategies[i.dataset.strat] = i.checked; });
  $$('#page-settings input[data-bool]').forEach((i) => { d[i.dataset.bool] = i.checked; });
  const m = $('#page-settings input[data-mode]');
  if (m) d.mode = m.checked ? 'scenario' : 'live';
}

function validateDraft(d) {
  if (!d.chains.length) return 'チェーンを1つ以上選択してください';
  if (!d.venues.length) return 'DEXを1つ以上選択してください';
  if (!d.strategies.dex_dex && !d.strategies.cex_dex) return '戦略を1つ以上有効にしてください';
  if (!(d.lot_jpy >= 1000)) return 'ロットは1,000円以上にしてください';
  if (!(d.interval_sec >= 2 && d.interval_sec <= 120)) return 'スキャン間隔は2〜120秒にしてください';
  return null;
}

function saveSettings() {
  readDraftFromForm();
  const err = validateDraft(App.draft);
  if (err) { toast(err, 'bad'); return; }
  const modeChanged = App.draft.mode !== App.settings.mode;
  App.settings = mergeSettings(App.draft);
  store.set('settings', App.settings);
  App.history = {};
  App.session.reasons = {};
  toast(modeChanged ? (App.settings.mode === 'scenario' ? '検証モードに切り替えました' : '通常モードに戻しました') : '設定を保存しました。次のスキャンから反映されます', 'ok');
  renderSettings();
  render();
  scanNow();
}

function setMode(m) {
  App.settings.mode = m;
  store.set('settings', App.settings);
  App.history = {};
  App.session.reasons = {};
  App.draft = null;
  toast(m === 'scenario' ? '検証モードに切り替えました（模擬ショックを加えます）' : '通常モードに戻しました', 'ok');
  render();
  scanNow();
}

// ====================================================================== architecture
function renderArchitecture() {
  const el = $('#page-architecture');
  const L = App.last;
  const tm = L ? L.timings : null;
  let timeline = '<div class="empty">スキャン待ち…</div>';
  if (tm) {
    const parts = [['市場データ（板・為替）', tm.market_ms, '#a58bff'], ['オンチェーン見積もり（2段階）', tm.quotes_ms, '#5b8cff'], ['ルート評価', Math.max(tm.eval_ms, 1), '#2fcf8e'], ['ペーパー執行（再見積もり）', tm.exec_ms, '#f4b546']];
    const tot = sum(parts, (p) => p[1]) || 1;
    timeline = `<div class="timeline">${parts.map(([l, v, c]) => `<div style="width:${(v / tot) * 100}%;background:${c}" title="${l} ${v}ms">${v / tot > 0.12 ? `${v}ms` : ''}</div>`).join('')}</div>
      <div class="legend" style="margin-top:10px">${parts.map(([l, v, c]) => `<span><i style="background:${c}"></i>${l} ${v}ms</span>`).join('')}</div>
      <div class="reason" style="margin-top:8px">合計 ${tm.total_ms}ms ・ ${L.stats.quotes}件の見積もりを Multicall3 でまとめ、チェーンごとに1回の通信で取得しています。</div>`;
  }
  const n = (t, d, extra = '') => `<div class="node ${extra}"><b>${t}</b>${d}</div>`;
  el.innerHTML = `
    <div class="card">
      <div class="card-head"><h3>処理の流れ</h3><span class="note">実線＝このプロトタイプで稼働中 ／ 点線＝本番版で追加</span></div>
      <div class="flow">
        <div class="flow-col"><h5>① データ取得</h5>
          ${n('DEX見積もりコントラクト', 'Arbitrum・Base の各DEXに、実際のロットで見積もりを依頼（手数料・インパクト込み）', 'hl')}
          ${n('ガス代・L1手数料', 'eth_gasPrice、ArbGasInfo、OP GasPriceOracle から取得')}
          ${n('Binance / OKX の板', 'CEX⇄DEX の判定と円換算の参照価格')}
          ${n('WebSocket・自前ノード', '新しいブロックごとに即時判定（ポーリング不要）', 'prod')}</div>
        <div class="flow-col"><h5>② Python エンジン</h5>
          ${n('価格取得（2段階）', '買い見積もり → その数量で売り見積もり。全プールを同じブロックで比較', 'hl')}
          ${n('ルート評価', '全ての買い×売りの組み合わせを、DEX手数料・インパクト・ガス・CEX手数料控除後で計算', 'hl')}
          ${n('リスク判定', '日次損失・連続Revert・同時実行・インパクト上限・緊急停止', 'hl')}</div>
        <div class="flow-col"><h5>③ 執行</h5>
          ${n('ペーパー執行', '数百ms後に両レッグを再見積もりし、最低受取額と利益ガードで成功／Revertを判定', 'hl')}
          ${n('裁定コントラクト（Solidity）', 'フラッシュローン → 買い → 売り → 返済 を1トランザクションで。利益が出なければRevert', 'prod')}
          ${n('プライベート送信', 'シーケンサー直接／Flashbots Protect', 'prod')}</div>
        <div class="flow-col"><h5>④ 監視・記録</h5>
          ${n('ダッシュボード', 'この画面。損益・判定理由・接続状態・緊急停止', 'hl')}
          ${n('ログ・履歴', '約定・アラートを記録（CSV出力）', 'hl')}
          ${n('通知', 'Slack / Discord / Telegram に約定と重要アラート', 'prod')}
          ${n('データベース', '約定・機会の全履歴を蓄積し、判定基準の見直しに利用', 'prod')}</div>
      </div>
    </div>
    <div class="split-eq">
      <div class="card"><div class="card-head"><h3>直近スキャンの処理時間</h3><span class="note">Vercel サーバーレス（東京リージョン）</span></div>${timeline}</div>
      <div class="card"><div class="card-head"><h3>コード構成（Python・標準ライブラリのみ）</h3></div>
        <ul class="clean">
          <li><span class="mono">engine/scanner.py</span> — 1スキャンの処理（取得 → 評価 → リスク → 執行）</li>
          <li><span class="mono">engine/strategy.py</span> — DEX⇄DEX・CEX⇄DEX の損益計算と判定（単体テスト付き）</li>
          <li><span class="mono">engine/paper.py</span> — ペーパー執行（再見積もり・ガード）</li>
          <li><span class="mono">engine/risk.py</span> — 日次損失・連続Revert・緊急停止</li>
          <li><span class="mono">engine/rpc.py</span> — RPC自動切替・Multicall3 一括取得</li>
          <li><span class="mono">engine/registry.py</span> — チェーン・トークン・プール登録（検証済みアドレス）</li>
          <li><span class="mono">bot.py</span> — 24時間稼働用ランナー（同じエンジンをループ実行）</li>
        </ul></div>
    </div>
    <div class="card"><div class="card-head"><h3>プロトタイプと本番版の違い</h3></div>
      <div class="table-wrap"><table class="cmp rt"><thead><tr><th></th><th>このプロトタイプ</th><th>本番版</th></tr></thead><tbody>
        <tr><td class="c-k">実行</td><td class="c-proto" data-label="このプロトタイプ">ペーパー執行（資金は動かない）</td><td class="c-prod" data-label="本番版">専用コントラクトでアトミック実行（フラッシュローン対応）</td></tr>
        <tr><td class="c-k">判定のタイミング</td><td class="c-proto" data-label="このプロトタイプ">数秒ごとのスキャン（公開RPC）</td><td class="c-prod" data-label="本番版">新しいブロックごと（WebSocket・専用RPC／自前ノード）</td></tr>
        <tr><td class="c-k">稼働環境</td><td class="c-proto" data-label="このプロトタイプ">Vercel（閲覧中のみスキャン）</td><td class="c-prod" data-label="本番版">東京リージョンのVPSで24時間常駐（Docker・自動再起動）</td></tr>
        <tr><td class="c-k">対象</td><td class="c-proto" data-label="このプロトタイプ">2チェーン・6DEX・14ペア・53プール</td><td class="c-prod" data-label="本番版">ご希望に合わせて拡張（Ethereum・他L2、多段ルート、三角裁定 等）</td></tr>
        <tr><td class="c-k">状態・履歴</td><td class="c-proto" data-label="このプロトタイプ">ブラウザに保存</td><td class="c-prod" data-label="本番版">データベースに保存、日次レポート</td></tr>
        <tr><td class="c-k">通知</td><td class="c-proto" data-label="このプロトタイプ">画面のアラート</td><td class="c-prod" data-label="本番版">Slack / Discord / Telegram</td></tr>
        <tr><td class="c-k">鍵・資金</td><td class="c-proto" data-label="このプロトタイプ">使用しない</td><td class="c-prod" data-label="本番版">専用ウォレット・最小限の資金・鍵はサーバー側で暗号化管理</td></tr>
      </tbody></table></div></div>
    <div class="card"><div class="card-head"><h3>なぜ「見送り」が多いのか</h3></div>
      <ul class="clean">
        <li>主要ペアの価格差は、手数料（多くは0.05〜0.3%）を超えた瞬間に他のBotがすぐ解消するため、数秒おきの確認では「手数料以下」になっていることがほとんどです。</li>
        <li>このツールは、見かけの価格差ではなく<b>手数料・価格インパクト・ガス代を引いた後</b>で判定するため、損をする取引を事前に除外できます。</li>
        <li>本番版では、ブロックごとの即時判定、流動性の薄いプールや多段ルートへの対象拡大、大口取引直後の価格のズレを狙う方式などで、実行できる機会を増やしていきます。</li>
        <li>「検証モード」に切り替えると、価格ショックを模擬的に発生させて、実行・Revert・自動停止の一連の動きを確認できます。</li>
      </ul></div>`;
}

// ====================================================================== events
// Phones: keep the opened monitor row on screen (below the sticky nav).
function revealSelected(behavior) {
  const row = $('#page-monitor tr.selected');
  if (!row) return;
  const top = row.getBoundingClientRect().top;
  if (top < 64 || top > window.innerHeight - 140) window.scrollTo({ top: window.scrollY + top - 72, behavior });
}

function setPage(p) {
  if (!PAGES[p]) p = 'dashboard';
  if (App.page === 'settings' && p !== 'settings') App.draft = null;
  App.page = p;
  $$('.page').forEach((s) => s.classList.toggle('active', s.id === `page-${p}`));
  if (p === 'settings') renderSettings();
  render();
  window.scrollTo({ top: 0 });
  const act = $('#nav a.active');
  if (act && isMobile()) act.scrollIntoView({ inline: 'center', block: 'nearest' });
  if (App.revealSel) { App.revealSel = false; if (isMobile()) revealSelected('auto'); }
}

document.addEventListener('click', (e) => {
  const t = e.target.closest('[data-act],[data-f],[data-sel],[data-goto]');
  if (!t) return;
  if (t.dataset.f) { App.filters[t.dataset.f] = t.dataset.v; render(); return; }
  if (t.dataset.sel) {
    if (isMobile()) { App.selected = App.selected === t.dataset.sel ? null : t.dataset.sel; render(); revealSelected('smooth'); return; }
    App.selected = t.dataset.sel;
    render();
    const d = $('#mon-detail');
    if (d && d.getBoundingClientRect().top < 70) window.scrollTo({ top: window.scrollY + d.getBoundingClientRect().top - 90, behavior: 'smooth' });
    return;
  }
  if (t.dataset.goto) { App.selected = t.dataset.goto; App.revealSel = true; App.filters.monChain = 'all'; App.filters.monStrat = 'all'; location.hash = '#monitor'; return; }
  const act = t.dataset.act;
  if (act === 'halt') { App.pending = 'halt'; toast('緊急停止を送信しました', 'warn'); scanNow(); }
  else if (act === 'resume') { App.pending = 'resume'; toast('再開を送信しました', 'ok'); scanNow(); }
  else if (act === 'mode-scenario') setMode('scenario');
  else if (act === 'mode-live') setMode('live');
  else if (act === 'close-intro') { App.introClosed = true; store.set('intro_closed', true); render(); }
  else if (act === 'csv') exportCSV();
  else if (act === 'clear-ledger') {
    if (confirm(`${mode() === 'scenario' ? '検証モード' : '通常モード'}の約定履歴をすべて消去します。よろしいですか？`)) {
      App.ledger[mode()] = []; store.set(`ledger.${mode()}`, []); App.pending = 'reset_day'; scanNow(); render();
    }
  } else if (act === 'clear-alerts') { App.alerts = []; store.set('alerts', []); render(); }
  else if (act === 'save') saveSettings();
  else if (act === 'discard') { renderSettings(); toast('変更を破棄しました'); }
  else if (act === 'reset-settings') { renderSettingsFrom(mergeSettings({ mode: App.settings.mode })); toast('初期値を読み込みました（「保存して反映」で適用）'); }
  else if (act === 'copy-cfg') {
    const txt = JSON.stringify(configObject(App.draft || App.settings), null, 2);
    (navigator.clipboard ? navigator.clipboard.writeText(txt) : Promise.reject()).then(() => toast('コピーしました', 'ok'), () => toast('コピーできませんでした', 'bad'));
  }
});

function renderSettingsFrom(draft) {
  const saved = App.settings;
  App.settings = draft;
  renderSettings();
  App.settings = saved;
}

document.addEventListener('input', (e) => {
  if (!e.target.closest('#page-settings')) return;
  readDraftFromForm();
  updatePreview();
});
document.addEventListener('change', (e) => {
  const c = e.target.closest('#page-settings .check');
  if (c) c.classList.toggle('on', e.target.checked);
  if (e.target.closest('#page-settings')) { readDraftFromForm(); updatePreview(); }
});

window.addEventListener('hashchange', () => setPage(location.hash.slice(1)));
document.addEventListener('visibilitychange', () => { if (!document.hidden) scanNow(); else render(); });
let resizeT;
window.addEventListener('resize', () => { clearTimeout(resizeT); resizeT = setTimeout(() => { if (App.page !== 'settings') render(); }, 150); });

// ====================================================================== boot
setPage(location.hash.slice(1) || 'dashboard');
tickClock();
setInterval(tickClock, 1000);
scan();
