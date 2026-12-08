/* ==========================================================================
   EdgeFR — Application statique (ES Module, zéro dépendance)
   Lit ./data/opportunities.json, ./data/performance.json et ./data/turf.json
   ========================================================================== */

const STORAGE_SETTINGS = 'edgefr_settings_v1';
const STORAGE_JOURNAL = 'edgefr_journal_v1';
const STORAGE_SEEN = 'edgefr_seen_opps_v1';
const REFRESH_MS = 60_000;

const TABS = ['value-bets', 'hippique', 'performance', 'journal', 'methode', 'reglages'];

const BOOK_META = {
  parionssport_fr: { title: 'Parions Sport', color: '#0ea5e9' },
  betclic_fr: { title: 'Betclic', color: '#f97316' },
  netbet_fr: { title: 'NetBet', color: '#f59e0b' },
  winamax_fr: { title: 'Winamax', color: '#ef4444' },
  unibet_fr: { title: 'Unibet', color: '#10b981' },
  pmu_fr: { title: 'PMU Sport', color: '#22c55e' },
  pinnacle: { title: 'Pinnacle', color: '#eab308' },
  betfair_ex_eu: { title: 'Betfair Ex.', color: '#fbbf24' },
};

const FLAG_META = {
  near_kickoff: { label: 'Départ <3h', cls: 'hot', tip: 'Match imminent : la cote de référence est très fiable.' },
  best_price: { label: 'Top cote', cls: '', tip: 'Meilleure cote disponible parmi les bookmakers ANJ scannés.' },
  stale_target: { label: 'Cote ancienne', cls: 'danger', tip: 'Cote du bookmaker FR non rafraîchie récemment — vérifiez sur le site.' },
  thin_reference: { label: 'Réf. secondaire', cls: 'hot', tip: 'Pinnacle absent : estimation basée sur une référence secondaire.' },
  high_odds: { label: 'Cote ≥4', cls: '', tip: 'Variance plus élevée sur les grosses cotes.' },
  outlier: { label: 'Écart fort', cls: 'danger', tip: 'Cote nettement au-dessus des autres bookmakers FR : risque d’erreur ou de cote périmée.' },
};

const DEFAULT_SETTINGS = {
  bankroll: 1000,
  kellyFraction: 0.25,
  maxStakePct: 0.02,
  minEv: 0.01,
  books: ['parionssport_fr', 'unibet_fr', 'netbet_fr', 'betclic_fr', 'winamax_fr', 'pmu_fr'],
  notifications: false,
  sound: false,
  theme: 'dark',
};

const state = {
  tab: 'value-bets',
  data: { opportunities: null, performance: null, turf: null },
  settings: loadJson(STORAGE_SETTINGS, DEFAULT_SETTINGS),
  journal: loadJson(STORAGE_JOURNAL, []),
  seenIds: new Set(loadJson(STORAGE_SEEN, [])),
  filters: {
    sport: 'ALL',
    books: null, // initialisé depuis settings.books
    minEv: null,
    grade: 'ALL',
    sort: 'score',
    hideSuspects: true,
  },
  perfBreakdown: 'bookmaker',
  activeOppId: null,
  timer: null,
};

// ---- Helpers --------------------------------------------------------------
function esc(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function loadJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return structuredClone(fallback);
    const parsed = JSON.parse(raw);
    if (Array.isArray(fallback)) return Array.isArray(parsed) ? parsed : structuredClone(fallback);
    return { ...structuredClone(fallback), ...parsed };
  } catch {
    return structuredClone(fallback);
  }
}

function saveJson(key, val) {
  try { localStorage.setItem(key, JSON.stringify(val)); } catch { /* quota */ }
}

const fmtDec = (n, d = 2) => (n == null || Number.isNaN(Number(n)) ? '—' : Number(n).toLocaleString('fr-FR', { minimumFractionDigits: d, maximumFractionDigits: d }));
const fmtEur = (n) => (n == null || Number.isNaN(Number(n)) ? '—' : `${Number(n).toLocaleString('fr-FR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`);
const fmtPct = (n, d = 1, signed = true) => {
  if (n == null || Number.isNaN(Number(n))) return '—';
  const v = Number(n) * 100;
  const sign = signed && v > 0 ? '+' : '';
  return `${sign}${v.toLocaleString('fr-FR', { minimumFractionDigits: d, maximumFractionDigits: d })} %`;
};

function fmtParisTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('fr-FR', { timeZone: 'Europe/Paris', weekday: 'short', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function fmtParisHour(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString('fr-FR', { timeZone: 'Europe/Paris', hour: '2-digit', minute: '2-digit' });
}

function fmtCountdown(iso) {
  if (!iso) return '';
  const diffMin = Math.round((new Date(iso).getTime() - Date.now()) / 60_000);
  if (diffMin <= 0) return 'en cours';
  if (diffMin < 60) return `dans ${diffMin} min`;
  const h = Math.floor(diffMin / 60);
  const m = diffMin % 60;
  if (h < 24) return `dans ${h}h${String(m).padStart(2, '0')}`;
  const days = Math.floor(h / 24);
  return `dans ${days}j ${h % 24}h`;
}

function computeStake(opp) {
  if (opp.suspect) return { frac: 0, stake: 0 };
  const p = Number(opp.fair_prob);
  const o = Number(opp.odds);
  if (!p || !o || o <= 1) return { frac: 0, stake: 0 };
  const kellyFull = Math.max(0, (p * o - 1) / (o - 1));
  const frac = Math.min(kellyFull * state.settings.kellyFraction, state.settings.maxStakePct);
  const raw = state.settings.bankroll * frac;
  const rounded = Math.floor(raw / 0.5 + 1e-9) * 0.5;
  return { frac, stake: rounded >= 1 ? rounded : 0 };
}

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add('hidden'), 2800);
}

function playChime() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(660, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(990, ctx.currentTime + 0.14);
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.28);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.3);
  } catch { /* audio bloqué */ }
}

function safeUrl(url) {
  if (!url) return '#';
  try {
    const u = new URL(url);
    return (u.protocol === 'https:' || u.protocol === 'http:') ? u.href : '#';
  } catch {
    return '#';
  }
}

// ---- Theme & Navigation ---------------------------------------------------
function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme === 'light' ? 'light' : 'dark');
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', theme === 'light' ? '#f4f6fa' : '#0B0D12');
}

function setTab(tab, updateHash = true) {
  if (!TABS.includes(tab)) tab = 'value-bets';
  state.tab = tab;
  document.querySelectorAll('[data-tab]').forEach((btn) => {
    btn.setAttribute('aria-selected', btn.dataset.tab === tab ? 'true' : 'false');
  });
  TABS.forEach((t) => {
    const panel = document.getElementById(`panel-${t}`);
    const active = t === tab;
    panel.classList.toggle('active', active);
    panel.hidden = !active;
  });
  if (updateHash && location.hash !== `#${tab}`) {
    history.replaceState(null, '', `#${tab}`);
  }
  renderActiveTab();
}

// ---- Data Loading ---------------------------------------------------------
async function fetchOptional(path) {
  try {
    const res = await fetch(`${path}?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

async function loadAll(isAuto = false) {
  const btn = document.getElementById('btn-refresh');
  btn.classList.add('spinning');
  const [opps, perf, turf] = await Promise.all([
    fetchOptional('./data/opportunities.json'),
    fetchOptional('./data/performance.json'),
    fetchOptional('./data/turf.json'),
  ]);
  btn.classList.remove('spinning');

  const prevIds = new Set(state.seenIds);
  state.data = { opportunities: opps, performance: perf, turf };

  // Notification navigateur si de nouvelles opportunités apparaissent lors d'un rechargement auto
  if (opps && Array.isArray(opps.opportunities)) {
    const fresh = opps.opportunities.filter(
      (o) => !o.suspect && o.ev >= state.settings.minEv && state.settings.books.includes(o.bookmaker) && !prevIds.has(o.id)
    );
    opps.opportunities.forEach((o) => state.seenIds.add(o.id));
    saveJson(STORAGE_SEEN, [...state.seenIds].slice(-400));

    if (isAuto && fresh.length > 0 && state.settings.notifications) {
      const top = fresh[0];
      if ('Notification' in window && Notification.permission === 'granted') {
        new Notification(`EdgeFR · +${fmtDec(top.ev * 100, 1)} % sur ${top.bookmaker_title}`, {
          body: `${top.selection_label} (${top.home} – ${top.away}) @ ${fmtDec(top.odds)}`,
          icon: './icon.svg',
        });
      }
      if (state.settings.sound) playChime();
    }
  }

  renderStatusBar();
  renderActiveTab();
}

function renderStatusBar() {
  const opps = state.data.opportunities;
  const demoBadge = document.getElementById('demo-badge');
  const dot = document.getElementById('freshness-dot');
  const text = document.getElementById('freshness-text');
  const pill = document.getElementById('freshness-pill');
  const quotaText = document.getElementById('quota-text');
  const quotaPill = document.getElementById('quota-pill');

  if (!opps) {
    demoBadge.classList.add('hidden');
    dot.className = 'pulse-dot rose';
    text.textContent = 'Aucune donnée';
    quotaText.textContent = '—';
    return;
  }

  demoBadge.classList.toggle('hidden', opps.source !== 'demo');
  const ageMin = opps.generated_at ? Math.max(0, Math.round((Date.now() - new Date(opps.generated_at).getTime()) / 60_000)) : null;
  if (ageMin == null) {
    dot.className = 'pulse-dot amber';
    text.textContent = 'Date inconnue';
  } else if (ageMin < 20) {
    dot.className = 'pulse-dot';
    text.textContent = ageMin === 0 ? 'À l’instant' : `Il y a ${ageMin} min`;
  } else if (ageMin < 120) {
    dot.className = 'pulse-dot amber';
    text.textContent = `Il y a ${ageMin} min`;
  } else {
    dot.className = 'pulse-dot rose';
    text.textContent = `Il y a ${Math.round(ageMin / 60)} h`;
  }
  pill.title = `Dernier scan : ${fmtParisTime(opps.generated_at)} · Prochain : ${fmtParisHour(opps.next_scan_at)}`;

  const q = opps.quota || {};
  const qLbl = quotaPill.querySelector('.quota-label');
  if (opps.source === 'direct') {
    if (qLbl) qLbl.textContent = 'DIRECT';
    quotaText.textContent = 'Illimité · 0 €';
    quotaPill.title = 'Collecte directe gratuite sans clé API : Pinnacle vs Parions Sport FDJ, Unibet FR, NetBet FR et Betclic FR (+ règlement auto ESPN)';
  } else if (q.remaining != null) {
    if (qLbl) qLbl.textContent = 'API';
    quotaText.textContent = `${q.remaining} cr.`;
    quotaPill.title = `Crédits API restants : ${q.remaining} · Utilisés : ${q.used ?? '?'} · Budget/jour : ${q.daily_budget ?? '?'}`;
  } else {
    if (qLbl) qLbl.textContent = 'MODE';
    quotaText.textContent = opps.source === 'demo' ? 'Démo' : '—';
  }

  const activeCount = (opps.opportunities || []).filter((o) => !o.suspect).length;
  document.getElementById('count-value-bets').textContent = String(activeCount);
  document.getElementById('count-journal').textContent = String(state.journal.length);
}

// ---- SVG Charts (fait main, zéro lib) -------------------------------------
function svgSparkline(points, width = 120, height = 30) {
  if (!points || points.length < 2) return '';
  const vals = points.map((p) => Number(p.count ?? 0));
  const min = Math.min(...vals);
  const max = Math.max(...vals, min + 1);
  const coords = vals.map((v, i) => {
    const x = (i / (vals.length - 1)) * (width - 4) + 2;
    const y = height - 4 - ((v - min) / (max - min)) * (height - 8);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  return `
    <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" class="sparkline" aria-hidden="true">
      <polyline fill="none" stroke="var(--emerald)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="${coords.join(' ')}" />
    </svg>`;
}

function svgEquityChart(series, { height = 220, showExpected = true, unit = 'u' } = {}) {
  if (!series || series.length < 2) {
    return `<div class="empty-state"><strong>Pas encore assez de points</strong>La courbe apparaîtra dès les premiers paris réglés.</div>`;
  }
  const W = 680;
  const H = height;
  const pad = { top: 14, right: 16, bottom: 26, left: 48 };
  const iw = W - pad.left - pad.right;
  const ih = H - pad.top - pad.bottom;

  const ys = [0, ...series.map((p) => p.flat)];
  if (showExpected) series.forEach((p) => ys.push(p.expected));
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const span = Math.max(maxY - minY, 1);

  const sx = (i) => pad.left + (i / (series.length - 1)) * iw;
  const sy = (v) => pad.top + ih - ((v - minY) / span) * ih;
  const zeroY = sy(0);

  const flatPts = series.map((p, i) => `${sx(i).toFixed(1)},${sy(p.flat).toFixed(1)}`).join(' ');
  const expPts = showExpected ? series.map((p, i) => `${sx(i).toFixed(1)},${sy(p.expected).toFixed(1)}`).join(' ') : '';
  const areaPts = `${pad.left},${zeroY.toFixed(1)} ${flatPts} ${sx(series.length - 1).toFixed(1)},${zeroY.toFixed(1)}`;
  const last = series[series.length - 1];
  const color = last.flat >= 0 ? 'var(--emerald)' : 'var(--rose)';

  const ticks = [minY, minY + span / 2, maxY];
  const gridHtml = ticks.map((t) => {
    const y = sy(t).toFixed(1);
    return `
      <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 4" />
      <text x="${pad.left - 8}" y="${Number(y) + 4}" text-anchor="end" font-size="10.5" fill="var(--text-3)" font-family="var(--font-mono)">${t > 0 ? '+' : ''}${fmtDec(t, 1)}${unit}</text>`;
  }).join('');

  return `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" class="chart-svg" role="img" aria-label="Courbe d'équité">
        <defs>
          <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${color}" stop-opacity="0.24" />
            <stop offset="100%" stop-color="${color}" stop-opacity="0.01" />
          </linearGradient>
        </defs>
        ${gridHtml}
        <line x1="${pad.left}" y1="${zeroY.toFixed(1)}" x2="${W - pad.right}" y2="${zeroY.toFixed(1)}" stroke="var(--border-strong)" />
        <polygon points="${areaPts}" fill="url(#eqGrad)" />
        ${showExpected ? `<polyline fill="none" stroke="var(--sky)" stroke-width="1.8" stroke-dasharray="5 4" points="${expPts}" />` : ''}
        <polyline fill="none" stroke="${color}" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="${flatPts}" />
        <circle cx="${sx(series.length - 1).toFixed(1)}" cy="${sy(last.flat).toFixed(1)}" r="4" fill="${color}" />
        <text x="${pad.left}" y="${H - 6}" font-size="10.5" fill="var(--text-3)" font-family="var(--font-mono)">${esc((series[0].ts || '').slice(0, 10))}</text>
        <text x="${W - pad.right}" y="${H - 6}" text-anchor="end" font-size="10.5" fill="var(--text-3)" font-family="var(--font-mono)">${esc((last.ts || '').slice(0, 10))}</text>
      </svg>
    </div>`;
}

function svgBucketChart(buckets) {
  if (!buckets || !buckets.length) return '';
  const W = 440;
  const H = 178;
  const pad = { top: 20, right: 12, bottom: 26, left: 42 };
  const iw = W - pad.left - pad.right;
  const ih = H - pad.top - pad.bottom;

  const rois = buckets.map((b) => b.roi * 100);
  const maxNeg = Math.max(20, ...rois.map((v) => (v < 0 ? -v : 0)));
  const minY = -maxNeg * 1.28;
  const maxY = Math.max(10, ...rois) * 1.15;
  const span = maxY - minY;
  const sy = (v) => pad.top + ih - ((v - minY) / span) * ih;
  const zeroY = sy(0);
  const slot = iw / buckets.length;
  const bw = Math.min(44, slot * 0.56);

  const bars = buckets.map((b, i) => {
    const val = b.roi * 100;
    const x = pad.left + i * slot + (slot - bw) / 2;
    const y = val >= 0 ? sy(val) : zeroY;
    const h = Math.max(2, Math.abs(sy(val) - zeroY));
    const fill = val >= 0 ? 'var(--emerald)' : 'var(--rose)';
    const lblY = val >= 0 ? y - 5 : y + h + 13;
    return `
      <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="4" fill="${fill}" opacity="0.88">
        <title>Cotes ${esc(b.bucket)} : ROI ${fmtPct(b.roi)} | Réussite ${fmtPct(b.win_rate, 1, false)} vs Implicite ${fmtPct(b.implied, 1, false)} (n=${b.n})</title>
      </rect>
      <text x="${(x + bw / 2).toFixed(1)}" y="${lblY.toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="${fill}" font-family="var(--font-mono)">${val > 0 ? '+' : ''}${val.toFixed(0)}%</text>
      <text x="${(x + bw / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" font-size="10.5" fill="var(--text-2)" font-family="var(--font-mono)">${esc(b.bucket)}</text>`;
  }).join('');

  return `
    <svg viewBox="0 0 ${W} ${H}" class="chart-svg" role="img" aria-label="ROI PMU par tranche de cote">
      <line x1="${pad.left}" y1="${zeroY.toFixed(1)}" x2="${W - pad.right}" y2="${zeroY.toFixed(1)}" stroke="var(--border-strong)" />
      <text x="${pad.left - 6}" y="${zeroY + 4}" text-anchor="end" font-size="10" fill="var(--text-3)" font-family="var(--font-mono)">0%</text>
      <text x="${pad.left - 6}" y="${pad.top + 4}" text-anchor="end" font-size="10" fill="var(--text-3)" font-family="var(--font-mono)">+${Math.round(maxY)}%</text>
      <text x="${pad.left - 6}" y="${H - pad.bottom}" text-anchor="end" font-size="10" fill="var(--text-3)" font-family="var(--font-mono)">-${Math.round(maxNeg)}%</text>
      ${bars}
    </svg>`;
}

// ---- TAB 1 : VALUE BETS ---------------------------------------------------
function renderValueBets() {
  const payload = state.data.opportunities;
  const kpiEl = document.getElementById('vb-kpis');
  const listEl = document.getElementById('vb-list');

  if (!payload) {
    kpiEl.innerHTML = '';
    listEl.innerHTML = `<div class="empty-state"><strong>Données indisponibles</strong>Lancez <code>python3 -m valuebet demo</code> ou vérifiez <code>web/data/opportunities.json</code>.</div>`;
    return;
  }

  const all = payload.opportunities || [];
  const clean = all.filter((o) => !o.suspect);
  const bestEv = clean.length ? Math.max(...clean.map((o) => o.ev)) : null;
  const avgEv = clean.length ? clean.reduce((a, o) => a + o.ev, 0) / clean.length : null;
  const gradeA = clean.filter((o) => o.grade === 'A').length;

  kpiEl.innerHTML = `
    <div class="kpi highlight">
      <div class="kpi-label"><span>Opportunités actives</span><span class="badge badge-emerald">${gradeA} Grade A</span></div>
      <div class="kpi-spark">
        <div class="kpi-val pos">${clean.length}</div>
        ${svgSparkline(payload.history || [])}
      </div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Meilleure EV</div>
      <div class="kpi-val pos">${bestEv != null ? fmtPct(bestEv) : '—'}</div>
      <div class="kpi-sub">Seuil actif : ≥ ${fmtPct(state.filters.minEv ?? state.settings.minEv, 1, false)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">EV moyenne</div>
      <div class="kpi-val">${avgEv != null ? fmtPct(avgEv) : '—'}</div>
      <div class="kpi-sub">${payload.stats?.suspects || 0} cote(s) suspecte(s) filtrée(s)</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Matchs scannés</div>
      <div class="kpi-val">${payload.stats?.events_scanned ?? 0}</div>
      <div class="kpi-sub">${payload.stats?.markets_scanned ?? 0} marchés · ${payload.stats?.sports_scanned ?? 0} ligues</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Bankroll locale</div>
      <div class="kpi-val">${fmtEur(state.settings.bankroll)}</div>
      <div class="kpi-sub">Kelly ${Math.round(state.settings.kellyFraction * 100)} % · cap ${fmtPct(state.settings.maxStakePct, 1, false)}</div>
    </div>`;

  // Filtres dynamiques (sports + bookmakers)
  const sports = ['ALL', ...new Set([...all, ...(payload.closest || [])].map((o) => o.sport_group))];
  const sportsEl = document.getElementById('filter-sports');
  sportsEl.innerHTML = sports.map((sp) => `
    <button class="chip ${state.filters.sport === sp ? 'active' : ''}" data-sport="${esc(sp)}">${sp === 'ALL' ? 'Tous sports' : esc(sp)}</button>
  `).join('');
  sportsEl.querySelectorAll('[data-sport]').forEach((b) => b.addEventListener('click', () => {
    state.filters.sport = b.dataset.sport;
    renderValueBets();
  }));

  const targetKeys = (payload.config?.target_books) || Object.keys(BOOK_META).filter((k) => k.endsWith('_fr'));
  if (!state.filters.books) state.filters.books = new Set(state.settings.books);
  const booksEl = document.getElementById('filter-books');
  booksEl.innerHTML = targetKeys.map((bk) => {
    const meta = BOOK_META[bk] || { title: bk, color: '#888' };
    const on = state.filters.books.has(bk);
    return `<button class="chip ${on ? 'active' : ''}" data-book="${esc(bk)}"><span class="dot" style="background:${meta.color}"></span>${esc(meta.title)}</button>`;
  }).join('');
  booksEl.querySelectorAll('[data-book]').forEach((b) => b.addEventListener('click', () => {
    const bk = b.dataset.book;
    if (state.filters.books.has(bk)) state.filters.books.delete(bk);
    else state.filters.books.add(bk);
    renderValueBets();
  }));

  const minEv = state.filters.minEv ?? state.settings.minEv;
  const filtered = all.filter((o) => {
    if (state.filters.hideSuspects && o.suspect) return false;
    if (state.filters.sport !== 'ALL' && o.sport_group !== state.filters.sport) return false;
    if (state.filters.books.size > 0 && !state.filters.books.has(o.bookmaker)) return false;
    if (o.ev < minEv) return false;
    if (state.filters.grade === 'A' && o.grade !== 'A') return false;
    if (state.filters.grade === 'AB' && !['A', 'B'].includes(o.grade)) return false;
    return true;
  });

  filtered.sort((a, b) => {
    if (a.suspect !== b.suspect) return a.suspect ? 1 : -1;
    switch (state.filters.sort) {
      case 'ev': return b.ev - a.ev;
      case 'time': return new Date(a.commence_time) - new Date(b.commence_time);
      case 'odds': return a.odds - b.odds;
      default: return (b.score - a.score) || (b.ev - a.ev);
    }
  });

  const closestEl = document.getElementById('vb-closest');
  const closest = payload.closest || [];

  if (!filtered.length) {
    const isDirect = payload.source === 'direct';
    const hiddenByEv = clean.filter((o) => o.ev < minEv).length;
    listEl.innerHTML = `
      <div class="empty-state" style="padding:26px 20px">
        <strong>${isDirect ? 'Aucune value bet ≥ ' + fmtPct(minEv, 1, false) + ' à cet instant précis' : 'Aucune opportunité avec ces filtres'}</strong>
        <p style="margin:6px 0 0">${hiddenByEv > 0
          ? `${hiddenByEv} opportunité(s) positive(s) existe(nt) entre ${fmtPct(payload.config?.min_ev ?? 0.01, 1, false)} et ${fmtPct(minEv, 1, false)}. <button class="btn btn-sm btn-primary" id="btn-lower-ev" style="margin-left:8px">Afficher dès ≥ 1 %</button>`
          : (isDirect
            ? `Le scanner direct surveille en continu <strong>${payload.stats?.events_scanned ?? 0} matchs ANJ</strong> (${payload.stats?.markets_scanned ?? 0} marchés) face à Pinnacle. Dès qu’une cote française décroche, elle apparaît ici et est suivie automatiquement en paper trading.`
            : 'Essayez d’abaisser le seuil EV ou d’activer davantage de bookmakers ANJ.')}</p>
      </div>`;
    const lowBtn = document.getElementById('btn-lower-ev');
    if (lowBtn) lowBtn.addEventListener('click', () => {
      state.filters.minEv = 0.01;
      document.getElementById('filter-min-ev').value = '0.01';
      renderValueBets();
    });
  } else {
    listEl.innerHTML = filtered.map((o) => {
      const meta = BOOK_META[o.bookmaker] || { title: o.bookmaker_title, color: '#888' };
      const { frac, stake } = computeStake(o);
      const flagsHtml = (o.flags || []).slice(0, 2).map((f) => {
        const fm = FLAG_META[f] || { label: f, cls: '', tip: f };
        return `<span class="flag-mini ${fm.cls}" title="${esc(fm.tip)}">${esc(fm.label)}</span>`;
      }).join('');
      const suspectTag = o.suspect ? `<span class="flag-mini danger" title="Cote probablement périmée ou erronée">Suspect</span>` : '';
      const robustTag = o.robust && !o.suspect ? `<span class="flag-mini" title="EV > 0 avec les 4 méthodes de dévig">Robuste</span>` : '';

      return `
        <div class="vb-row ${o.suspect ? 'suspect' : ''}" data-opp-id="${esc(o.id)}" tabindex="0" role="button" aria-label="Détail ${esc(o.selection_label)}">
          <div class="vb-col-match">
            <div class="vb-match-top">
              <span class="grade grade-${esc(o.grade)}" title="Grade de fiabilité ${esc(o.grade)} (score ${o.score}/100)">${esc(o.grade)}</span>
              <span>${esc(o.sport_group)} · ${esc(o.sport_title)}</span>
            </div>
            <div class="vb-match-name">${esc(o.home)} – ${esc(o.away)}</div>
            <div class="vb-time">${esc(fmtParisTime(o.commence_time))} · <span class="muted">${esc(fmtCountdown(o.commence_time))}</span></div>
          </div>
          <div class="vb-col-sel">
            <div class="vb-sel">${esc(o.selection_label)}</div>
            <div class="vb-mkt"><span>${esc(o.market_label)}</span>${robustTag}${suspectTag}${flagsHtml}</div>
          </div>
          <div class="vb-col-book">
            <span class="book-pill"><span class="book-dot" style="background:${meta.color}"></span>${esc(o.bookmaker_title)}</span>
          </div>
          <div class="vb-col-odds num">
            <div class="odds-main">${fmtDec(o.odds)}</div>
            <div class="odds-fair">juste ${fmtDec(o.fair_odds)}</div>
          </div>
          <div class="vb-col-ev num">
            <span class="ev-big ${o.suspect ? 'suspect' : ''}">${fmtPct(o.ev)}</span>
          </div>
          <div class="vb-col-stake num">
            <div class="stake-val">${o.suspect ? '0,00 €' : fmtEur(stake)}</div>
            <div class="stake-pct">${o.suspect ? 'à vérifier' : `${fmtPct(frac, 2, false)} BR`}</div>
          </div>
          <div class="vb-col-actions vb-actions">
            <a class="btn btn-primary btn-sm" href="${esc(safeUrl(o.bookmaker_url))}" target="_blank" rel="noopener noreferrer" data-stop>Parier ↗</a>
            <button class="btn btn-sm" data-log-opp="${esc(o.id)}" data-stop title="Enregistrer ce pari dans mon journal">+ Journal</button>
          </div>
        </div>`;
    }).join('');

    listEl.querySelectorAll('[data-stop]').forEach((el) => el.addEventListener('click', (e) => e.stopPropagation()));
    listEl.querySelectorAll('[data-log-opp]').forEach((btn) => btn.addEventListener('click', () => {
      const opp = all.find((x) => x.id === btn.dataset.logOpp);
      if (opp) openBetModalFromOpp(opp);
    }));
    listEl.querySelectorAll('.vb-row').forEach((row) => {
      const open = () => openDrawer(row.dataset.oppId);
      row.addEventListener('click', open);
      row.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
    });
  }

  // Radar en direct : cotes ANJ les plus proches de basculer en value (preuve de collecte temps réel)
  if (closestEl) {
    const filteredClosest = closest.filter((o) => {
      if (state.filters.sport !== 'ALL' && o.sport_group !== state.filters.sport) return false;
      if (state.filters.books.size > 0 && !state.filters.books.has(o.bookmaker)) return false;
      return true;
    });
    if (!filteredClosest.length) {
      closestEl.classList.add('hidden');
      closestEl.innerHTML = '';
    } else {
      closestEl.classList.remove('hidden');
      closestEl.innerHTML = `
        <div class="card section-card">
          <div class="section-head">
            <div>
              <h3 class="section-title">Radar marché en direct — Cotes ANJ les plus proches de la value</h3>
              <p class="section-sub">Comparaison temps réel Pinnacle (dévigé) vs bookmakers français — à surveiller avant coup d’envoi (ne pas miser tant que EV &lt; +${fmtPct(minEv, 1, false)})</p>
            </div>
            <span class="badge badge-sky">${filteredClosest.length} marchés suivis</span>
          </div>
          <div class="data-table-wrap" style="max-height:280px">
            <table class="data-table">
              <thead><tr><th>Match</th><th>Sélection</th><th>Bookmaker</th><th class="num">Cote ANJ</th><th class="num">Juste (Pin.)</th><th class="num">EV actuelle</th></tr></thead>
              <tbody>
                ${filteredClosest.map((o) => {
                  const meta = BOOK_META[o.bookmaker] || { title: o.bookmaker_title, color: '#888' };
                  return `
                    <tr data-closest-id="${esc(o.id)}" style="cursor:pointer">
                      <td><strong>${esc(o.home)} – ${esc(o.away)}</strong> <span class="faint">${esc(o.sport_title)} · ${esc(fmtCountdown(o.commence_time))}</span></td>
                      <td>${esc(o.selection_label)} <span class="faint">(${esc(o.market_label)})</span></td>
                      <td><span class="book-pill" style="padding:2px 7px;font-size:11.5px"><span class="book-dot" style="background:${meta.color}"></span>${esc(o.bookmaker_title)}</span></td>
                      <td class="num"><strong>${fmtDec(o.odds)}</strong></td>
                      <td class="num muted">${fmtDec(o.fair_odds)}</td>
                      <td class="num ${o.ev >= 0 ? 'pos' : 'warn'}" style="font-weight:700">${fmtPct(o.ev, 2)}</td>
                    </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        </div>`;
      closestEl.querySelectorAll('[data-closest-id]').forEach((row) => {
        row.addEventListener('click', () => openDrawer(row.dataset.closestId));
      });
    }
  }
}

// ---- Detail Drawer --------------------------------------------------------
function openDrawer(oppId) {
  const opps = [
    ...(state.data.opportunities?.opportunities || []),
    ...(state.data.opportunities?.closest || []),
  ];
  const o = opps.find((x) => x.id === oppId);
  if (!o) return;
  state.activeOppId = oppId;
  const { frac, stake } = computeStake(o);
  const refBooks = (o.reference?.books || []).map((k) => BOOK_META[k]?.title || k).join(' + ') || 'référence sharp';
  const refOddsEntries = Object.entries(o.reference?.odds || {});
  const methods = Object.entries(o.ev_by_method || {});
  const maxEvBar = Math.max(0.12, ...methods.map(([, v]) => Math.abs(v)));

  const allBooks = [
    { title: `${o.bookmaker_title} (sélectionné)`, odds: o.odds, mine: true },
    ...(o.other_books || []).map((b) => ({ title: b.title, odds: b.odds, mine: false })),
  ].sort((a, b) => b.odds - a.odds);
  const maxOddsBar = Math.max(...allBooks.map((b) => b.odds), o.fair_odds);

  document.getElementById('drawer-title-wrap').innerHTML = `
    <div class="vb-match-top" style="margin-bottom:4px">
      <span class="grade grade-${esc(o.grade)}">${esc(o.grade)}</span>
      <span>${esc(o.sport_title)} · ${esc(fmtParisTime(o.commence_time))}</span>
    </div>
    <div style="font-size:16px;font-weight:800">${esc(o.home)} – ${esc(o.away)}</div>
    <div class="muted" style="font-size:13px;margin-top:2px">${esc(o.selection_label)} (${esc(o.market_label)})</div>`;

  document.getElementById('drawer-body').innerHTML = `
    <div class="explain-box" style="${o.suspect ? 'background:var(--rose-bg);border-color:var(--rose-border)' : ''}">
      ${o.suspect ? '<strong>Attention (cote suspecte) :</strong> ' : ''}
      La cote juste estimée depuis <strong>${esc(refBooks)}</strong> (méthode ${esc(o.reference?.method || 'power')}) est
      <strong class="mono">${fmtDec(o.fair_odds)}</strong> (${fmtPct(o.fair_prob, 1, false)} de chances).
      <strong>${esc(o.bookmaker_title)}</strong> propose <strong class="mono">${fmtDec(o.odds)}</strong>, soit une espérance mathématique de
      <strong class="mono">${fmtPct(o.ev)}</strong>.
    </div>

    <div class="grid-equal">
      <div class="mini-stat"><div class="lbl">Mise conseillée (Kelly)</div><div class="val pos">${o.suspect ? '0,00 €' : fmtEur(stake)}</div></div>
      <div class="mini-stat"><div class="lbl">Part bankroll · Score</div><div class="val">${fmtPct(frac, 2, false)} · ${o.score}/100</div></div>
    </div>

    <div class="card section-card" style="padding:12px 14px">
      <div class="section-head" style="margin-bottom:8px">
        <h4 class="section-title">Robustesse multi-dévig</h4>
        <span class="badge ${o.robust ? 'badge-emerald' : 'badge-amber'}">${o.robust ? 'Robuste (4/4 > 0)' : 'Sensible à la méthode'}</span>
      </div>
      ${methods.map(([m, val]) => `
        <div class="bar-row">
          <span class="muted">${esc(m)}</span>
          <div class="bar-track"><div class="bar-fill ${val < 0 ? 'neg' : ''}" style="width:${Math.min(100, (Math.abs(val) / maxEvBar) * 100).toFixed(0)}%"></div></div>
          <span class="num ${val >= 0 ? 'pos' : 'neg'}" style="font-weight:700">${fmtPct(val)}</span>
        </div>`).join('')}
    </div>

    <div class="card section-card" style="padding:12px 14px">
      <div class="section-head" style="margin-bottom:8px">
        <h4 class="section-title">Marché référence (${esc(refBooks)})</h4>
        <span class="badge badge-neutral">Marge ${fmtPct(o.reference?.margin, 2, false)}</span>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        ${refOddsEntries.map(([name, pr]) => `
          <div class="mini-stat" style="flex:1;min-width:95px">
            <div class="lbl">${esc(name === 'Draw' ? 'Match nul' : name)}</div>
            <div class="val">${fmtDec(pr)}</div>
          </div>`).join('')}
      </div>
      <div class="faint" style="font-size:11px;margin-top:8px">
        Âge cote référence : ${o.reference?.age_s != null ? `${Math.round(o.reference.age_s / 60)} min` : '—'} ·
        Première détection : ${esc(fmtParisHour(o.first_seen))}
      </div>
    </div>

    <div class="card section-card" style="padding:12px 14px">
      <h4 class="section-title" style="margin-bottom:8px">Comparaison bookmakers ANJ</h4>
      ${allBooks.map((b) => `
        <div class="bar-row">
          <span class="${b.mine ? '' : 'muted'}" style="${b.mine ? 'font-weight:700' : ''}">${esc(b.title)}</span>
          <div class="bar-track"><div class="bar-fill" style="width:${((b.odds / maxOddsBar) * 100).toFixed(0)}%;background:${b.mine ? 'var(--emerald)' : 'var(--sky)'}"></div></div>
          <span class="num" style="font-weight:700">${fmtDec(b.odds)}</span>
        </div>`).join('')}
    </div>

    <div style="display:flex;gap:8px">
      <a class="btn btn-primary" style="flex:1;justify-content:center" href="${esc(safeUrl(o.bookmaker_url))}" target="_blank" rel="noopener noreferrer">Ouvrir ${esc(o.bookmaker_title)} ↗</a>
      <button class="btn" id="drawer-log-btn" style="flex:1;justify-content:center">+ Enregistrer dans mon journal</button>
    </div>`;

  document.getElementById('drawer-log-btn').addEventListener('click', () => {
    closeDrawer();
    openBetModalFromOpp(o);
  });

  document.getElementById('drawer-backdrop').classList.remove('hidden');
  document.getElementById('detail-drawer').classList.remove('hidden');
}

function closeDrawer() {
  document.getElementById('drawer-backdrop').classList.add('hidden');
  document.getElementById('detail-drawer').classList.add('hidden');
  state.activeOppId = null;
}

// ---- TAB 2 : HIPPIQUE (PMU) -----------------------------------------------
function renderTurf() {
  const root = document.getElementById('turf-root');
  const t = state.data.turf;
  if (!t) {
    root.innerHTML = `<div class="card empty-state"><strong>Module hippique non généré</strong>Lancez <code>python3 -m valuebet.turf scan</code> pour récupérer les courses PMU du jour.</div>`;
    return;
  }

  const bt = t.backtest || {};
  const isNeg = bt.roi == null || bt.roi <= 0;
  const isStrong = !isNeg && (bt.z_score ?? 0) >= 1.65;
  const bannerCls = isNeg ? 'negative' : (isStrong ? 'positive' : '');
  const picks = t.picks || [];
  const races = t.races || [];
  const todaySim = t.today_simulation || null;
  const btEquity = bt.equity || [];
  const favBench = bt.benchmark_fav_roi != null ? ` · vs favoris ${fmtPct(bt.benchmark_fav_roi)}` : '';

  root.innerHTML = `
    <div class="verdict-banner ${bannerCls}">
      <div>
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">
          <span class="badge ${isNeg ? 'badge-rose' : 'badge-amber'}">${isNeg ? 'EXPÉRIMENTAL — BACKTEST NÉGATIF' : 'EXPÉRIMENTAL — PARI MUTUEL'}</span>
          <span class="faint mono" style="font-size:11.5px">${esc(bt.period || 'Backtest PMU')} · ${bt.n_races ?? 0} courses OOS${esc(favBench)}</span>
        </div>
        <h2 class="section-title" style="font-size:15.5px;margin-bottom:5px">Verdict honnête du backtest PMU (${esc(bt.strategy || 'Simple Gagnant')})</h2>
        <p style="margin:0;font-size:13px;color:var(--text-2);line-height:1.5">${esc(bt.verdict || '')}</p>
        <div class="verdict-kpis">
          <div class="mini-stat"><div class="lbl">ROI OOS</div><div class="val ${bt.roi > 0 ? 'pos' : 'neg'}">${fmtPct(bt.roi)}</div></div>
          <div class="mini-stat"><div class="lbl">Paris simulés</div><div class="val">${bt.n_bets ?? 0}</div></div>
          <div class="mini-stat"><div class="lbl">Réussite · Cote</div><div class="val">${fmtPct(bt.hit_rate, 0, false)} · ${fmtDec(bt.avg_odds, 1)}</div></div>
          <div class="mini-stat"><div class="lbl">Max drawdown</div><div class="val neg">-${fmtDec(bt.max_drawdown, 1)}u</div></div>
        </div>
      </div>
      <div class="card" style="padding:12px 14px;background:color-mix(in srgb, var(--surface-1) 80%, transparent)">
        <div class="section-head" style="margin-bottom:4px">
          <h3 class="section-title" style="font-size:12.5px">Biais favori-outsider mesuré sur PMU</h3>
          <span class="faint mono" style="font-size:11px">Prélèvement ~${fmtPct(t.model?.takeout_simple_gagnant ?? 0.16, 1, false)}</span>
        </div>
        ${svgBucketChart(bt.by_odds_bucket || [])}
      </div>
    </div>

    ${btEquity.length >= 2 ? `
      <div class="card section-card" style="margin-bottom:14px">
        <div class="section-head">
          <div>
            <h3 class="section-title">Courbe d’équité simulée hors-échantillon (${bt.n_bets ?? 0} paris PMU)</h3>
            <p class="section-sub">Profit cumulé à mise fixe (1u) sur ${bt.n_races ?? 0} courses françaises réelles — comparé au prélèvement mutuel (~15,6 %)</p>
          </div>
          <span class="badge ${bt.profit >= 0 ? 'badge-emerald' : 'badge-rose'} mono">${bt.profit > 0 ? '+' : ''}${fmtDec(bt.profit, 1)}u</span>
        </div>
        ${svgEquityChart(btEquity, { height: 185, showExpected: false, unit: 'u' })}
      </div>` : ''}

    <div class="section-head" style="margin-top:4px">
      <div>
        <h3 class="section-title">Signaux simulés du jour (${esc(t.date || '')})</h3>
        <p class="section-sub">${esc(t.model?.notes || '')}</p>
      </div>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
        ${todaySim && todaySim.n_signals > 0 ? `<span class="badge ${todaySim.profit >= 0 ? 'badge-emerald' : 'badge-neutral'} mono">Aujourd’hui : ${todaySim.wins}/${todaySim.n_signals} gagnés (${todaySim.profit > 0 ? '+' : ''}${fmtDec(todaySim.profit, 1)}u)</span>` : ''}
        <span class="badge badge-neutral">${picks.length} signal(aux) · ${races.length} courses</span>
      </div>
    </div>

    ${picks.length ? `
      <div class="picks-grid">
        ${picks.map((p) => {
          const resBadge = p.result === 'won'
            ? `<span class="badge badge-emerald">Gagné +${fmtDec(p.profit, 1)}u</span>`
            : p.result === 'lost'
              ? `<span class="badge badge-rose">Perdu -1,0u</span>`
              : `<span class="badge badge-amber">Ouverte</span>`;
          const metricLabel = p.ev >= 0
            ? `<span class="pos" style="font-weight:800">EV ${fmtPct(p.ev)}</span>`
            : `<span class="warn" style="font-weight:700" title="Avantage modèle relatif avant prélèvement PMU (EV nette : ${fmtPct(p.ev)})">Modèle ${fmtPct(p.rel_edge ?? p.ev)}</span>`;
          return `
          <div class="pick-card">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <span class="badge badge-sky">${esc(p.race_id)} · ${esc(p.hippodrome)}</span>
              <div style="display:flex;align-items:center;gap:6px">${resBadge}<span class="mono muted" style="font-size:11.5px">${esc(fmtParisHour(p.start))}</span></div>
            </div>
            <div style="font-weight:800;font-size:14.5px">N°${p.num} ${esc(p.name)}</div>
            <div style="display:flex;justify-content:space-between;align-items:baseline;font-family:var(--font-mono)">
              <span>Cote <strong>${fmtDec(p.odds_live, 1)}</strong> <span class="faint">(réf ${fmtDec(p.odds_ref, 1)} · juste ${fmtDec(p.fair_odds, 1)})</span></span>
              ${metricLabel}
            </div>
            <div class="muted" style="font-size:11.5px">${esc(p.reason)}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-top:2px">
              <span class="faint mono" style="font-size:11px">Mise suggérée : ${p.stake_units > 0 ? `${fmtDec(p.stake_units, 2)}u` : '0u (expérimental)'}</span>
              <a class="btn btn-sm" href="https://www.pmu.fr/turf/" target="_blank" rel="noopener noreferrer">PMU ↗</a>
            </div>
          </div>`;
        }).join('')}
      </div>` : `<div class="card empty-state" style="padding:18px;margin-bottom:14px"><strong>Aucun signal détecté sur le programme du jour</strong>Les courses restent consultables ci-dessous.</div>`}

    <div class="section-head"><h3 class="section-title">Programme PMU du jour (${races.length} courses)</h3></div>
    <div class="race-list">
      ${races.slice(0, 40).map((r, idx) => `
        <details class="race-item" ${idx === 0 ? 'open' : ''}>
          <summary>
            <div style="display:flex;align-items:center;gap:8px;min-width:0">
              <span class="badge ${r.status === 'open' ? 'badge-emerald' : 'badge-neutral'}">${esc(r.race_id)}</span>
              <strong>${esc(r.hippodrome)}</strong>
              <span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.label)}</span>
            </div>
            <div style="display:flex;align-items:center;gap:10px;flex-shrink:0" class="mono">
              <span class="faint" style="font-size:11.5px">${esc(r.discipline)} · ${r.distance}m · ${r.n_runners}p</span>
              <span>${esc(fmtParisHour(r.start))}</span>
              <span class="badge ${r.status === 'open' ? 'badge-sky' : 'badge-neutral'}">${r.status === 'open' ? 'Ouverte' : (r.status === 'done' ? 'Terminée' : 'Fermée')}</span>
            </div>
          </summary>
          <div class="data-table-wrap" style="max-height:240px">
            <table class="data-table">
              <thead><tr><th>N°</th><th>Cheval</th><th class="num">Cote réf.</th><th class="num">Cote live</th><th class="num">Proba modèle</th><th class="num">EV</th><th class="num">Arr.</th></tr></thead>
              <tbody>
                ${(r.runners || []).map((rn) => `
                  <tr style="${rn.pick ? 'background:var(--emerald-bg)' : ''}">
                    <td class="mono">${rn.num}</td>
                    <td><strong>${esc(rn.name)}</strong> ${rn.pick ? '<span class="badge badge-emerald">Signal</span>' : ''}</td>
                    <td class="num">${fmtDec(rn.odds_ref, 1)}</td>
                    <td class="num"><strong>${fmtDec(rn.odds_live, 1)}</strong></td>
                    <td class="num">${rn.model_prob != null ? fmtPct(rn.model_prob, 1, false) : '—'}</td>
                    <td class="num ${rn.ev > 0 ? 'pos' : 'muted'}">${rn.ev != null ? fmtPct(rn.ev) : '—'}</td>
                    <td class="num">${rn.finish === 1 ? '<span class="badge badge-emerald">1er</span>' : (rn.finish ?? '—')}</td>
                  </tr>`).join('')}
              </tbody>
            </table>
          </div>
        </details>`).join('')}
    </div>`;
}

// ---- TAB 3 : PERFORMANCE (CLV & PAPER TRADING) ----------------------------
function renderPerformance() {
  const root = document.getElementById('perf-root');
  const p = state.data.performance;
  if (!p) {
    root.innerHTML = `<div class="card empty-state"><strong>Aucun historique de performance</strong>Les alertes seront suivies automatiquement (CLV et résultats).</div>`;
    return;
  }

  const s = p.summary || {};
  const breakdown = state.perfBreakdown === 'bookmaker' ? (p.by_bookmaker || []) : (p.by_sport || []);

  root.innerHTML = `
    <div class="kpi-strip">
      <div class="kpi highlight" title="Closing Line Value : écart moyen entre la cote captée et la cote juste de clôture Pinnacle. C'est l'indicateur le plus fiable de rentabilité long terme.">
        <div class="kpi-label"><span>CLV moyen (Indicateur n°1)</span><span class="badge badge-emerald">Clôture</span></div>
        <div class="kpi-val ${(s.avg_clv ?? 0) >= 0 ? 'pos' : 'neg'}">${s.avg_clv != null ? fmtPct(s.avg_clv, 2) : '—'}</div>
        <div class="kpi-sub">${s.n_with_clv ?? 0} alertes avec cote de clôture</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">% battant la clôture</div>
        <div class="kpi-val">${s.pct_beat_close != null ? fmtPct(s.pct_beat_close, 1, false) : '—'}</div>
        <div class="kpi-sub">Objectif pro : &gt; 55 %</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">ROI flat (1u/pari)</div>
        <div class="kpi-val ${(s.flat_roi ?? 0) >= 0 ? 'pos' : 'neg'}">${s.flat_roi != null ? fmtPct(s.flat_roi, 2) : '—'}</div>
        <div class="kpi-sub">Réussite ${s.hit_rate != null ? fmtPct(s.hit_rate, 1, false) : '—'} · Cote moy. ${fmtDec(s.avg_odds)}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Profit flat / Espéré</div>
        <div class="kpi-val ${(s.flat_profit ?? 0) >= 0 ? 'pos' : 'neg'}">${s.flat_profit != null ? `${s.flat_profit > 0 ? '+' : ''}${fmtDec(s.flat_profit, 2)}u` : '—'}</div>
        <div class="kpi-sub">Espéré : +${fmtDec(s.expected_profit ?? 0, 2)}u · Kelly : ${fmtEur(s.kelly_profit)}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Alertes suivies</div>
        <div class="kpi-val">${s.n_alerts ?? 0}</div>
        <div class="kpi-sub">${s.n_settled ?? 0} réglées · ${(s.n_alerts ?? 0) - (s.n_settled ?? 0)} en attente</div>
      </div>
    </div>

    <div class="grid-2" style="margin-bottom:14px">
      <div class="card section-card">
        <div class="section-head">
          <div>
            <h3 class="section-title">Courbe d’équité (Paper trading)</h3>
            <p class="section-sub">Profit cumulé à mise fixe (1u) comparé à l’espérance mathématique cumulée</p>
          </div>
          <div class="chart-legend">
            <span><i class="legend-swatch" style="background:${(s.flat_profit ?? 0) >= 0 ? 'var(--emerald)' : 'var(--rose)'}"></i>Réalisé</span>
            <span><i class="legend-swatch" style="background:var(--sky)"></i>Espéré</span>
          </div>
        </div>
        ${svgEquityChart(p.equity || [], { height: 225, showExpected: true, unit: 'u' })}
      </div>

      <div class="card section-card">
        <div class="section-head">
          <h3 class="section-title">Ventilation</h3>
          <div style="display:flex;gap:4px">
            <button class="chip ${state.perfBreakdown === 'bookmaker' ? 'active' : ''}" id="pb-book">Bookmakers</button>
            <button class="chip ${state.perfBreakdown === 'sport' ? 'active' : ''}" id="pb-sport">Sports</button>
          </div>
        </div>
        <div class="data-table-wrap" style="max-height:240px">
          <table class="data-table">
            <thead><tr><th>Nom</th><th class="num">Nb</th><th class="num">CLV moy.</th><th class="num">ROI</th></tr></thead>
            <tbody>
              ${breakdown.map((row) => `
                <tr>
                  <td><strong>${esc(row.title || row.key)}</strong></td>
                  <td class="num">${row.n}</td>
                  <td class="num ${(row.avg_clv ?? 0) >= 0 ? 'pos' : 'neg'}">${row.avg_clv != null ? fmtPct(row.avg_clv, 2) : '—'}</td>
                  <td class="num ${(row.roi ?? 0) >= 0 ? 'pos' : 'neg'}">${row.roi != null ? fmtPct(row.roi, 1) : '—'}</td>
                </tr>`).join('') || '<tr><td colspan="4" class="muted">Aucune donnée</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="card section-card">
      <div class="section-head">
        <h3 class="section-title">Derniers paris suivis automatiquement</h3>
        <span class="faint mono" style="font-size:11.5px">${(p.bets || []).length} entrées affichées</span>
      </div>
      ${(p.bets || []).length ? `
        <div class="data-table-wrap" style="max-height:270px">
          <table class="data-table">
            <thead><tr><th>Date</th><th>Match</th><th>Sélection</th><th>Book</th><th class="num">Cote</th><th class="num">EV</th><th class="num">CLV</th><th class="num">Résultat</th></tr></thead>
            <tbody>
              ${(p.bets || []).slice(0, 80).map((b) => {
                const badge = b.result === 'won' || b.result === 'half_won' ? 'badge-emerald'
                  : b.result === 'lost' || b.result === 'half_lost' ? 'badge-rose'
                  : b.result === 'void' ? 'badge-neutral' : 'badge-amber';
                const lbl = { won: 'Gagné', lost: 'Perdu', void: 'Remb.', pending: 'Attente', half_won: '½ Gagné', half_lost: '½ Perdu' }[b.result] || b.result;
                return `
                  <tr>
                    <td class="mono faint">${esc((b.commence_time || '').slice(5, 16).replace('T', ' '))}</td>
                    <td><strong>${esc(b.event)}</strong> <span class="faint">${esc(b.sport_title)}</span></td>
                    <td>${esc(b.selection_label)}</td>
                    <td>${esc(b.bookmaker_title)}</td>
                    <td class="num">${fmtDec(b.odds)}</td>
                    <td class="num pos">${fmtPct(b.ev)}</td>
                    <td class="num ${(b.clv ?? 0) >= 0 ? 'pos' : 'neg'}">${b.clv != null ? fmtPct(b.clv) : '—'}</td>
                    <td class="num"><span class="badge ${badge}">${lbl}${b.profit != null ? ` ${b.profit > 0 ? '+' : ''}${fmtDec(b.profit, 2)}u` : ''}</span></td>
                  </tr>`;
              }).join('')}
            </tbody>
          </table>
        </div>` : (() => {
          const ops = state.data.opportunities;
          const activeBooks = (ops?.bookmakers || []).filter((b) => b.role === 'target' && b.events > 0);
          return `
            <div class="empty-state" style="padding:20px;text-align:left">
              <strong>Paper trading sport armé — en attente du premier décrochage ANJ ≥ ${fmtPct(ops?.config?.min_ev ?? 0.01, 1, false)}</strong>
              <p style="margin:6px 0 10px">Le moteur surveille actuellement <strong>${ops?.stats?.events_scanned ?? 0} matchs (${ops?.stats?.markets_scanned ?? 0} marchés)</strong>. Dès qu’une cote française dépasse la cote juste Pinnacle d’au moins ${fmtPct(ops?.config?.min_ev ?? 0.01, 1, false)} (souvent 1 à 3 h avant le coup d’envoi sur mouvements sharp), le pari est automatiquement enregistré ici, suivi jusqu’à la clôture (CLV) puis réglé automatiquement via les scores ESPN.</p>
              ${activeBooks.length ? `
                <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
                  ${activeBooks.map((b) => `<span class="badge badge-neutral mono">${esc(b.title)} : ${b.events} matchs · marge moy. ${b.avg_margin != null ? fmtPct(b.avg_margin, 1, false) : '—'}</span>`).join('')}
                </div>` : ''}
            </div>`;
        })()}
    </div>`;

  document.getElementById('pb-book').addEventListener('click', () => { state.perfBreakdown = 'bookmaker'; renderPerformance(); });
  document.getElementById('pb-sport').addEventListener('click', () => { state.perfBreakdown = 'sport'; renderPerformance(); });
}

// ---- TAB 4 : MON JOURNAL (localStorage) -----------------------------------
function journalProfit(b) {
  if (b.status === 'won') return b.stake * (b.odds - 1);
  if (b.status === 'lost') return -b.stake;
  return 0;
}

function renderJournal() {
  const root = document.getElementById('journal-root');
  const bets = state.journal;
  const settled = bets.filter((b) => b.status === 'won' || b.status === 'lost' || b.status === 'void');
  const decided = settled.filter((b) => b.status !== 'void');
  const staked = decided.reduce((a, b) => a + b.stake, 0);
  const net = decided.reduce((a, b) => a + journalProfit(b), 0);
  const roi = staked > 0 ? net / staked : null;
  const currentBr = state.settings.bankroll + net;
  const wins = decided.filter((b) => b.status === 'won').length;
  const pending = bets.filter((b) => b.status === 'pending').length;

  // Courbe personnelle
  let cum = 0;
  const eq = [...decided].sort((a, b) => (a.createdAt || '').localeCompare(b.createdAt || '')).map((b) => {
    cum += journalProfit(b);
    return { ts: b.createdAt || '', flat: cum, expected: cum };
  });

  root.innerHTML = `
    <div class="kpi-strip">
      <div class="kpi highlight">
        <div class="kpi-label">Bankroll actuelle</div>
        <div class="kpi-val">${fmtEur(currentBr)}</div>
        <div class="kpi-sub">Initiale : ${fmtEur(state.settings.bankroll)}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Profit net</div>
        <div class="kpi-val ${net >= 0 ? 'pos' : 'neg'}">${net > 0 ? '+' : ''}${fmtEur(net)}</div>
        <div class="kpi-sub">Total misé : ${fmtEur(staked)}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">ROI personnel</div>
        <div class="kpi-val ${(roi ?? 0) >= 0 ? 'pos' : 'neg'}">${roi != null ? fmtPct(roi, 2) : '—'}</div>
        <div class="kpi-sub">${wins} gagnés / ${decided.length - wins} perdus</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">En attente</div>
        <div class="kpi-val warn">${pending}</div>
        <div class="kpi-sub">${bets.length} paris enregistrés au total</div>
      </div>
      <div class="kpi" style="justify-content:center;gap:6px">
        <button class="btn btn-primary" id="j-add" style="justify-content:center">+ Ajouter un pari</button>
        <div style="display:flex;gap:5px">
          <button class="btn btn-sm" id="j-csv" style="flex:1;justify-content:center">CSV</button>
          <button class="btn btn-sm" id="j-json" style="flex:1;justify-content:center">JSON</button>
          <label class="btn btn-sm" style="flex:1;justify-content:center;cursor:pointer">Import<input type="file" id="j-import" accept=".json" hidden /></label>
        </div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card section-card">
        <div class="section-head">
          <h3 class="section-title">Mes paris enregistrés (stockage local navigateur)</h3>
          ${bets.length ? `<button class="btn btn-sm btn-danger" id="j-clear">Tout effacer</button>` : ''}
        </div>
        ${bets.length ? `
          <div class="data-table-wrap" style="max-height:360px">
            <table class="data-table">
              <thead><tr><th>Match</th><th>Sélection</th><th>Book</th><th class="num">Cote</th><th class="num">Mise</th><th>Statut</th><th class="num">P&amp;L</th><th></th></tr></thead>
              <tbody>
                ${bets.map((b) => {
                  const pnl = b.status === 'pending' ? null : journalProfit(b);
                  return `
                    <tr>
                      <td><strong>${esc(b.event)}</strong><div class="faint mono" style="font-size:10.5px">${esc((b.createdAt || '').slice(0, 10))}</div></td>
                      <td>${esc(b.selection)}</td>
                      <td>${esc(b.book)}</td>
                      <td class="num">${fmtDec(b.odds)}</td>
                      <td class="num">${fmtEur(b.stake)}</td>
                      <td>
                        <select class="status-select" data-j-status="${esc(b.id)}">
                          <option value="pending" ${b.status === 'pending' ? 'selected' : ''}>En attente</option>
                          <option value="won" ${b.status === 'won' ? 'selected' : ''}>Gagné</option>
                          <option value="lost" ${b.status === 'lost' ? 'selected' : ''}>Perdu</option>
                          <option value="void" ${b.status === 'void' ? 'selected' : ''}>Remboursé</option>
                        </select>
                      </td>
                      <td class="num ${pnl == null ? 'muted' : (pnl >= 0 ? 'pos' : 'neg')}">${pnl == null ? '—' : `${pnl > 0 ? '+' : ''}${fmtEur(pnl)}`}</td>
                      <td><button class="btn btn-ghost btn-sm" data-j-del="${esc(b.id)}" title="Supprimer">✕</button></td>
                    </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>` : `<div class="empty-state"><strong>Votre journal est vide</strong>Cliquez sur « + Journal » sur une value bet ou sur « + Ajouter un pari » pour suivre votre bankroll réelle.</div>`}
      </div>

      <div class="card section-card">
        <div class="section-head"><h3 class="section-title">Évolution P&amp;L personnel (€)</h3></div>
        ${svgEquityChart(eq, { height: 260, showExpected: false, unit: ' €' })}
      </div>
    </div>`;

  document.getElementById('j-add').addEventListener('click', () => openBetModal());
  document.getElementById('j-csv').addEventListener('click', exportJournalCsv);
  document.getElementById('j-json').addEventListener('click', exportJournalJson);
  document.getElementById('j-import').addEventListener('change', importJournalJson);
  const clr = document.getElementById('j-clear');
  if (clr) clr.addEventListener('click', () => {
    if (!confirm('Effacer tout le journal personnel ?')) return;
    state.journal = [];
    saveJson(STORAGE_JOURNAL, state.journal);
    renderStatusBar();
    renderJournal();
    showToast('Journal réinitialisé.');
  });

  root.querySelectorAll('[data-j-status]').forEach((sel) => sel.addEventListener('change', () => {
    const item = state.journal.find((x) => x.id === sel.dataset.jStatus);
    if (item) {
      item.status = sel.value;
      saveJson(STORAGE_JOURNAL, state.journal);
      renderJournal();
    }
  }));
  root.querySelectorAll('[data-j-del]').forEach((btn) => btn.addEventListener('click', () => {
    state.journal = state.journal.filter((x) => x.id !== btn.dataset.jDel);
    saveJson(STORAGE_JOURNAL, state.journal);
    renderStatusBar();
    renderJournal();
  }));
}

function downloadFile(name, content, type) {
  const blob = new Blob([content], { type });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function exportJournalCsv() {
  const cols = ['createdAt', 'sport', 'event', 'selection', 'book', 'odds', 'fairOdds', 'stake', 'status', 'profit'];
  const rows = [cols.join(';')];
  for (const b of state.journal) {
    const pnl = b.status === 'pending' ? '' : journalProfit(b).toFixed(2);
    const vals = [b.createdAt, b.sport, b.event, b.selection, b.book, b.odds, b.fairOdds ?? '', b.stake, b.status, pnl];
    rows.push(vals.map((v) => `"${String(v ?? '').replace(/"/g, '""')}"`).join(';'));
  }
  downloadFile('edgefr-journal.csv', rows.join('\n'), 'text/csv;charset=utf-8');
  showToast('Export CSV téléchargé.');
}

function exportJournalJson() {
  downloadFile('edgefr-journal.json', JSON.stringify(state.journal, null, 2), 'application/json');
  showToast('Export JSON téléchargé.');
}

function importJournalJson(e) {
  const file = e.target.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const arr = JSON.parse(String(reader.result));
      if (!Array.isArray(arr)) throw new Error('Format invalide');
      const cleaned = arr.filter((x) => x && x.event && Number(x.odds) > 1 && Number(x.stake) > 0).map((x) => ({
        id: String(x.id || `imp_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
        createdAt: String(x.createdAt || new Date().toISOString()),
        event: String(x.event),
        selection: String(x.selection || ''),
        book: String(x.book || 'Autre ANJ'),
        sport: String(x.sport || 'Sport'),
        odds: Number(x.odds),
        fairOdds: x.fairOdds ? Number(x.fairOdds) : null,
        stake: Number(x.stake),
        status: ['pending', 'won', 'lost', 'void'].includes(x.status) ? x.status : 'pending',
      }));
      state.journal = cleaned;
      saveJson(STORAGE_JOURNAL, state.journal);
      renderStatusBar();
      renderJournal();
      showToast(`${cleaned.length} paris importés.`);
    } catch {
      showToast('Fichier JSON invalide.');
    }
  };
  reader.readAsText(file);
}

// ---- Bet Modal ------------------------------------------------------------
function openBetModal(prefill = {}) {
  document.getElementById('bf-id').value = prefill.id || '';
  document.getElementById('bf-event').value = prefill.event || '';
  document.getElementById('bf-selection').value = prefill.selection || '';
  document.getElementById('bf-book').value = prefill.book || 'Winamax';
  document.getElementById('bf-sport').value = prefill.sport || 'Football';
  document.getElementById('bf-odds').value = prefill.odds ? Number(prefill.odds).toFixed(2) : '';
  document.getElementById('bf-stake').value = prefill.stake ? Number(prefill.stake).toFixed(2) : '10.00';
  document.getElementById('bf-fair').value = prefill.fairOdds ? Number(prefill.fairOdds).toFixed(2) : '';
  document.getElementById('bf-status').value = prefill.status || 'pending';

  document.getElementById('modal-backdrop').classList.remove('hidden');
  document.getElementById('bet-modal').classList.remove('hidden');
  document.getElementById('bf-odds').focus();
}

function openBetModalFromOpp(opp) {
  const { stake } = computeStake(opp);
  openBetModal({
    event: `${opp.home} – ${opp.away}`,
    selection: `${opp.selection_label} (${opp.market_label})`,
    book: opp.bookmaker_title,
    sport: opp.sport_group,
    odds: opp.odds,
    fairOdds: opp.fair_odds,
    stake: stake || 10,
  });
}

function closeBetModal() {
  document.getElementById('modal-backdrop').classList.add('hidden');
  document.getElementById('bet-modal').classList.add('hidden');
}

// ---- TAB 5 : MÉTHODE & RÈGLES ---------------------------------------------
function renderMethod() {
  const root = document.getElementById('method-root');
  const cfg = state.data.opportunities?.config || {};

  root.innerHTML = `
    <div class="grid-4" style="margin-bottom:14px">
      <div class="step-card">
        <span class="step-num">01 · COLLECTE DIRECTE</span>
        <h3>Flux gratuit sans clé API</h3>
        <p>Collecte en direct les cotes publiques de <strong>Pinnacle</strong> (API Guest), <strong>Parions Sport FDJ</strong> (SQLite officiel), <strong>Unibet FR</strong>, <strong>NetBet FR</strong> et <strong>Betclic FR</strong> (+ règlement auto des scores via ESPN) — sans quota ni contournement.</p>
      </div>
      <div class="step-card">
        <span class="step-num">02 · DÉVIG</span>
        <h3>Probabilité juste</h3>
        <p>Retire la faible marge de Pinnacle (~2,5 %) par 4 modèles mathématiques (Power, Shin, Multiplicative, Additive) pour isoler la probabilité réelle de chaque issue.</p>
      </div>
      <div class="step-card">
        <span class="step-num">03 · APPARIEMENT &amp; FILTRES</span>
        <h3>Zéro faux positif ANJ</h3>
        <p>Appariement bilingue strict FR/EN (garde U21/Femmes/Réserves, écart horaire ≤ 90 min, contrôle anti-inversion) + filtrage des cotes périmées ou suspectes.</p>
      </div>
      <div class="step-card">
        <span class="step-num">04 · KELLY &amp; CLV</span>
        <h3>Mise calibrée &amp; preuve</h3>
        <p>Dimensionne la mise en Kelly fractionné (1/4 Kelly plafonné) et suit la cote de clôture (CLV) + les résultats ESPN pour prouver mathématiquement l’avantage dans la durée.</p>
      </div>
    </div>

    <div class="grid-equal" style="margin-bottom:14px">
      <div class="card section-card">
        <h3 class="section-title" style="margin-bottom:10px">Règles actives du moteur</h3>
        <table class="data-table">
          <tbody>
            <tr><td class="muted">Mode de collecte</td><td class="num"><strong>${esc(state.data.opportunities?.source === 'direct' ? 'Direct gratuit (0 €, sans clé)' : (state.data.opportunities?.source || 'direct'))}</strong></td></tr>
            <tr><td class="muted">Références « sharp »</td><td class="num"><strong>${esc((cfg.reference_books || ['pinnacle']).join(', '))}</strong></td></tr>
            <tr><td class="muted">Bookmakers cibles (ANJ)</td><td class="num"><strong>${esc((cfg.target_books || []).map((k) => BOOK_META[k]?.title || k).join(', ') || 'ANJ')}</strong></td></tr>
            <tr><td class="muted">Méthode de dévig</td><td class="num"><strong>${esc(cfg.devig || 'power')}</strong></td></tr>
            <tr><td class="muted">Plage EV (normal / suspect)</td><td class="num"><strong>${fmtPct(cfg.min_ev ?? 0.01, 1, false)} → ${fmtPct(cfg.max_ev ?? 0.25, 0, false)}</strong></td></tr>
            <tr><td class="muted">Plage de cotes</td><td class="num"><strong>${fmtDec(cfg.min_odds ?? 1.2)} – ${fmtDec(cfg.max_odds ?? 8.0)}</strong></td></tr>
            <tr><td class="muted">Marge max référence</td><td class="num"><strong>${fmtPct(cfg.max_ref_margin ?? 0.07, 1, false)}</strong></td></tr>
            <tr><td class="muted">Alertes push</td><td class="num"><strong>EV ≥ ${fmtPct(cfg.alert_min_ev ?? 0.025, 1, false)} · Grades ${esc((cfg.alert_grades || ['A', 'B']).join('/'))}</strong></td></tr>
          </tbody>
        </table>
      </div>

      <div class="card section-card">
        <h3 class="section-title" style="margin-bottom:10px">Glossaire essentiel</h3>
        <dl class="glossary" style="margin:0">
          <div class="gloss-item"><dt>EV (Expected Value)</dt><dd>Espérance par euro misé : <code>p × cote − 1</code>. Une EV de +5 % rapporte en moyenne +5 € pour 100 € joués sur un grand volume.</dd></div>
          <div class="gloss-item"><dt>CLV (Closing Line Value)</dt><dd>Rapport entre votre cote et la cote juste au coup d’envoi. Battre la clôture est le seul signal fiable à court terme.</dd></div>
          <div class="gloss-item"><dt>Dévig (Power / Shin)</dt><dd>Retire la commission du bookmaker tout en corrigeant le biais favori-outsider (les outsiders sont sur-taxés).</dd></div>
          <div class="gloss-item"><dt>Parions Sport Point de Vente</dt><dd>Offre publique officielle FDJ jouable par QR code en bureau de tabac : aucune limitation de compte possible.</dd></div>
        </dl>
      </div>
    </div>

    <div class="warning-box">
      <strong>Réalité du marché français &amp; jeu responsable :</strong>
      En raison de la fiscalité française ANJ, les marges des bookmakers français oscillent entre 10 % et 15 % : les vraies value bets apparaissent surtout lors des mouvements rapides de Pinnacle (1 à 3 h avant le coup d’envoi) ou sur les marchés Plus/Moins et Handicaps. Winamax FR étant protégé par un système anti-bot, il n’est pas collecté directement.
      <strong>Les jeux d’argent sont interdits aux mineurs (-18 ans)</strong>. Aide : <strong>Joueurs Info Service — 09 74 75 13 13</strong> · <code>anj.fr</code>.
    </div>`;
}

// ---- TAB 6 : RÉGLAGES (localStorage) --------------------------------------
function renderSettings() {
  const root = document.getElementById('settings-root');
  const s = state.settings;
  const targetKeys = ['parionssport_fr', 'unibet_fr', 'netbet_fr', 'betclic_fr', 'winamax_fr', 'pmu_fr'];
  const notifPerm = 'Notification' in window ? Notification.permission : 'unsupported';

  root.innerHTML = `
    <div class="grid-equal">
      <div class="card section-card">
        <h3 class="section-title" style="margin-bottom:12px">Gestion de bankroll &amp; filtres par défaut</h3>
        <div class="form-grid">
          <label class="field">
            <span>Bankroll de référence (€)</span>
            <input type="number" id="set-br" min="10" step="50" value="${s.bankroll}" />
          </label>
          <label class="field">
            <span>Fraction de Kelly</span>
            <select id="set-kelly">
              <option value="0.125" ${s.kellyFraction === 0.125 ? 'selected' : ''}>1/8 Kelly (très prudent)</option>
              <option value="0.25" ${s.kellyFraction === 0.25 ? 'selected' : ''}>1/4 Kelly (recommandé)</option>
              <option value="0.5" ${s.kellyFraction === 0.5 ? 'selected' : ''}>1/2 Kelly (agressif)</option>
            </select>
          </label>
          <label class="field">
            <span>Mise maximale (% bankroll)</span>
            <select id="set-cap">
              <option value="0.01" ${s.maxStakePct === 0.01 ? 'selected' : ''}>1,0 %</option>
              <option value="0.02" ${s.maxStakePct === 0.02 ? 'selected' : ''}>2,0 % (recommandé)</option>
              <option value="0.03" ${s.maxStakePct === 0.03 ? 'selected' : ''}>3,0 %</option>
              <option value="0.05" ${s.maxStakePct === 0.05 ? 'selected' : ''}>5,0 %</option>
            </select>
          </label>
          <label class="field">
            <span>EV minimale affichée</span>
            <select id="set-minev">
              <option value="0.01" ${s.minEv === 0.01 ? 'selected' : ''}>1,0 %</option>
              <option value="0.02" ${s.minEv === 0.02 ? 'selected' : ''}>2,0 %</option>
              <option value="0.03" ${s.minEv === 0.03 ? 'selected' : ''}>3,0 %</option>
              <option value="0.05" ${s.minEv === 0.05 ? 'selected' : ''}>5,0 %</option>
            </select>
          </label>
        </div>

        <h3 class="section-title" style="margin:18px 0 8px">Bookmakers ANJ où j’ai un compte</h3>
        <div class="book-switch-grid">
          ${targetKeys.map((bk) => {
            const meta = BOOK_META[bk];
            const on = s.books.includes(bk);
            return `
              <label class="book-switch ${on ? 'on' : ''}">
                <span style="display:flex;align-items:center;gap:8px"><span class="book-dot" style="background:${meta.color}"></span>${esc(meta.title)}</span>
                <input type="checkbox" data-set-book="${esc(bk)}" ${on ? 'checked' : ''} />
              </label>`;
          }).join('')}
        </div>
      </div>

      <div class="card section-card">
        <h3 class="section-title" style="margin-bottom:12px">Alertes navigateur &amp; apparence</h3>
        <div style="display:flex;flex-direction:column;gap:12px">
          <div class="mini-stat" style="display:flex;align-items:center;justify-content:space-between;gap:10px">
            <div>
              <div style="font-weight:700">Notifications navigateur</div>
              <div class="faint" style="font-size:11.5px">Alerte automatique dès qu’une nouvelle value bet apparaît au rafraîchissement (60 s). Statut : <strong>${esc(notifPerm)}</strong></div>
            </div>
            <label style="display:flex;align-items:center;gap:8px">
              <input type="checkbox" id="set-notif" ${s.notifications ? 'checked' : ''} />
            </label>
          </div>

          <div class="mini-stat" style="display:flex;align-items:center;justify-content:space-between;gap:10px">
            <div>
              <div style="font-weight:700">Signal sonore discret</div>
              <div class="faint" style="font-size:11.5px">Bip synthétisé (Web Audio API) lors d’une nouvelle détection.</div>
            </div>
            <input type="checkbox" id="set-sound" ${s.sound ? 'checked' : ''} />
          </div>

          <div style="display:flex;gap:8px">
            <button class="btn" id="set-test-alert">Tester l’alerte</button>
          </div>

          <div class="mini-stat" style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:4px">
            <div>
              <div style="font-weight:700">Thème de l’interface</div>
              <div class="faint" style="font-size:11.5px">Obsidian Sombre (idéal trading) ou Editorial Clair.</div>
            </div>
            <div style="display:flex;gap:6px">
              <button class="chip ${s.theme === 'dark' ? 'active' : ''}" id="set-theme-dark">Sombre</button>
              <button class="chip ${s.theme === 'light' ? 'active' : ''}" id="set-theme-light">Clair</button>
            </div>
          </div>

          <div class="faint" style="font-size:11.5px;margin-top:6px">
            Raccourcis clavier : touches <code>1</code> à <code>6</code> pour changer d’onglet, <code>R</code> pour actualiser, <code>Échap</code> pour fermer les panneaux.
          </div>
        </div>
      </div>
    </div>`;

  const saveAndSync = () => {
    saveJson(STORAGE_SETTINGS, state.settings);
    state.filters.books = new Set(state.settings.books);
    state.filters.minEv = state.settings.minEv;
    document.getElementById('filter-min-ev').value = String(state.settings.minEv);
    showToast('Réglages enregistrés.');
  };

  document.getElementById('set-br').addEventListener('change', (e) => {
    const v = Math.max(10, Number(e.target.value) || 1000);
    state.settings.bankroll = v;
    saveAndSync();
  });
  document.getElementById('set-kelly').addEventListener('change', (e) => {
    state.settings.kellyFraction = Number(e.target.value);
    saveAndSync();
  });
  document.getElementById('set-cap').addEventListener('change', (e) => {
    state.settings.maxStakePct = Number(e.target.value);
    saveAndSync();
  });
  document.getElementById('set-minev').addEventListener('change', (e) => {
    state.settings.minEv = Number(e.target.value);
    saveAndSync();
  });
  root.querySelectorAll('[data-set-book]').forEach((cb) => cb.addEventListener('change', () => {
    const bk = cb.dataset.setBook;
    if (cb.checked && !state.settings.books.includes(bk)) state.settings.books.push(bk);
    if (!cb.checked) state.settings.books = state.settings.books.filter((x) => x !== bk);
    cb.closest('.book-switch').classList.toggle('on', cb.checked);
    saveAndSync();
  }));
  document.getElementById('set-notif').addEventListener('change', async (e) => {
    if (e.target.checked && 'Notification' in window && Notification.permission === 'default') {
      await Notification.requestPermission();
    }
    state.settings.notifications = e.target.checked;
    saveJson(STORAGE_SETTINGS, state.settings);
    renderSettings();
  });
  document.getElementById('set-sound').addEventListener('change', (e) => {
    state.settings.sound = e.target.checked;
    saveJson(STORAGE_SETTINGS, state.settings);
  });
  document.getElementById('set-test-alert').addEventListener('click', () => {
    playChime();
    if ('Notification' in window && Notification.permission === 'granted') {
      new Notification('EdgeFR · Test alerte', { body: 'Les alertes navigateur fonctionnent correctement.', icon: './icon.svg' });
    }
    showToast('Alerte de test déclenchée.');
  });
  document.getElementById('set-theme-dark').addEventListener('click', () => {
    state.settings.theme = 'dark'; applyTheme('dark'); saveJson(STORAGE_SETTINGS, state.settings); renderSettings();
  });
  document.getElementById('set-theme-light').addEventListener('click', () => {
    state.settings.theme = 'light'; applyTheme('light'); saveJson(STORAGE_SETTINGS, state.settings); renderSettings();
  });
}

function renderActiveTab() {
  switch (state.tab) {
    case 'value-bets': renderValueBets(); break;
    case 'hippique': renderTurf(); break;
    case 'performance': renderPerformance(); break;
    case 'journal': renderJournal(); break;
    case 'methode': renderMethod(); break;
    case 'reglages': renderSettings(); break;
  }
}

// ---- Boot & Event Wiring --------------------------------------------------
function init() {
  applyTheme(state.settings.theme);
  state.filters.books = new Set(state.settings.books);
  state.filters.minEv = state.settings.minEv;

  const evSel = document.getElementById('filter-min-ev');
  evSel.value = String(state.settings.minEv);
  evSel.addEventListener('change', () => { state.filters.minEv = Number(evSel.value); renderValueBets(); });

  const grSel = document.getElementById('filter-grade');
  grSel.addEventListener('change', () => { state.filters.grade = grSel.value; renderValueBets(); });

  const sortSel = document.getElementById('filter-sort');
  sortSel.addEventListener('change', () => { state.filters.sort = sortSel.value; renderValueBets(); });

  const hideCb = document.getElementById('filter-hide-suspects');
  hideCb.addEventListener('change', () => { state.filters.hideSuspects = hideCb.checked; renderValueBets(); });

  document.querySelectorAll('[data-tab]').forEach((btn) => btn.addEventListener('click', () => setTab(btn.dataset.tab)));
  document.getElementById('btn-refresh').addEventListener('click', () => loadAll(false));
  document.getElementById('btn-theme').addEventListener('click', () => {
    state.settings.theme = state.settings.theme === 'dark' ? 'light' : 'dark';
    applyTheme(state.settings.theme);
    saveJson(STORAGE_SETTINGS, state.settings);
    if (state.tab === 'reglages') renderSettings();
  });

  document.getElementById('drawer-close').addEventListener('click', closeDrawer);
  document.getElementById('drawer-backdrop').addEventListener('click', closeDrawer);
  document.getElementById('modal-close').addEventListener('click', closeBetModal);
  document.getElementById('bf-cancel').addEventListener('click', closeBetModal);
  document.getElementById('modal-backdrop').addEventListener('click', closeBetModal);

  document.getElementById('bet-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const item = {
      id: document.getElementById('bf-id').value || `bet_${Date.now()}`,
      createdAt: new Date().toISOString(),
      event: document.getElementById('bf-event').value.trim(),
      selection: document.getElementById('bf-selection').value.trim(),
      book: document.getElementById('bf-book').value,
      sport: document.getElementById('bf-sport').value.trim() || 'Sport',
      odds: Number(document.getElementById('bf-odds').value),
      fairOdds: Number(document.getElementById('bf-fair').value) || null,
      stake: Number(document.getElementById('bf-stake').value),
      status: document.getElementById('bf-status').value,
    };
    state.journal.unshift(item);
    saveJson(STORAGE_JOURNAL, state.journal);
    closeBetModal();
    renderStatusBar();
    if (state.tab === 'journal') renderJournal();
    showToast('Pari ajouté à votre journal.');
  });

  // Raccourcis clavier 1-6, R, Échap
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closeDrawer(); closeBetModal(); return; }
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key >= '1' && e.key <= '6') {
      setTab(TABS[Number(e.key) - 1]);
    } else if (e.key.toLowerCase() === 'r') {
      loadAll(false);
    }
  });

  window.addEventListener('hashchange', () => {
    const h = location.hash.replace('#', '');
    if (TABS.includes(h) && h !== state.tab) setTab(h, false);
  });

  if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
    navigator.serviceWorker.register('./sw.js').catch(() => {});
  }

  const initial = location.hash.replace('#', '');
  setTab(TABS.includes(initial) ? initial : 'value-bets', false);
  loadAll(false);
  state.timer = setInterval(() => loadAll(true), REFRESH_MS);
}

init();
