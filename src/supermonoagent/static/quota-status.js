/* Additive status-bar Coding Plan quota pill and popover; preserves all existing footer controls. */
(() => {
  'use strict';
  const footer = document.querySelector('footer');
  if (!footer) return;
  const spacer = footer.querySelector('.footer-spacer');
  if (!spacer) return;

  const style = document.createElement('style');
  style.textContent = [
    '#quota-status-pill{max-width:220px;min-width:0;flex:0 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;border:1px solid var(--border,#303030);background:var(--card,#1d1d1d);color:var(--foreground,#e5e5e5);border-radius:10px;padding:1px 8px;font-size:10px;line-height:18px;cursor:pointer}',
    '#quota-status-pill:hover{background:var(--accent,#292929)}',
    '#quota-status-pill[data-level="warning"]{border-color:#b8860b;color:#f0c674}',
    '#quota-status-pill[data-level="exhausted"]{border-color:#a33;color:#f08080}',
    '#quota-popover{position:fixed;z-index:80;width:320px;max-width:calc(100vw - 16px);max-height:60vh;overflow:auto;background:var(--card,#1d1d1d);border:1px solid #444;border-radius:8px;padding:10px 12px;box-shadow:0 12px 32px #000a;color:var(--foreground,#e5e5e5);font-size:12px}',
    '#quota-popover .qp-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;padding-bottom:6px;border-bottom:1px solid var(--border,#303030)}',
    '#quota-popover .qp-card{padding:6px 0;border-bottom:1px solid #282828}',
    '#quota-popover .qp-card:last-child{border-bottom:none}',
    '#quota-popover .qp-title{display:flex;justify-content:space-between;gap:6px;font-weight:600;margin-bottom:4px}',
    '#quota-popover .qp-meta{font-size:11px;color:var(--muted,#999);font-weight:400}',
    '#quota-popover .qp-row{display:flex;justify-content:space-between;gap:6px;font-size:11px;margin:4px 0 2px}',
    '#quota-popover .qp-bar{height:5px;background:#2b2b2b;border-radius:3px;overflow:hidden}',
    '#quota-popover .qp-bar>i{display:block;height:100%;background:#4caf50}',
    '#quota-popover .qp-bar.low>i{background:#e0a020}#quota-popover .qp-bar.empty>i{background:#d9534f}',
  ].join('\n');
  document.head.append(style);

  const pill = document.createElement('button');
  pill.id = 'quota-status-pill';
  pill.type = 'button';
  pill.hidden = true;
  pill.setAttribute('aria-haspopup', 'dialog');
  pill.setAttribute('aria-expanded', 'false');
  pill.title = '查看 Coding Plan 账号剩余额度';
  spacer.before(pill);

  const popover = document.createElement('div');
  popover.id = 'quota-popover';
  popover.hidden = true;
  popover.setAttribute('role', 'dialog');
  popover.setAttribute('aria-label', 'Coding Plan 额度详情');
  document.body.append(popover);

  let latestSummary = null;
  let customEndpoint = '';
  let customToken = '';

  const readStore = (s, k) => { try { return s.getItem(k) || ''; } catch { return ''; } };

  function resolveConfig() {
    if (customEndpoint && customToken) return { url: customEndpoint, token: customToken };
    const ws = window.smaWorkspace;
    let relayOrigin = '';
    let token = '';
    if (ws?.connections) {
      for (const host of ws.connections.values()) {
        if (host?.config?.relay && host?.config?.token) {
          try {
            const u = new URL(host.config.relay, location.origin);
            if (!['localhost', '127.0.0.1', '[::1]', '::1'].includes(u.hostname)) {
              relayOrigin = (u.protocol === 'ws:' ? 'http:' : 'https:') + '//' + u.host;
              token = host.config.token;
              break;
            }
          } catch {}
        }
      }
    }
    if (!relayOrigin) {
      const def = document.getElementById('default-relay')?.value || '';
      if (def) {
        try {
          const u = new URL(def, location.origin);
          relayOrigin = (u.protocol === 'ws:' ? 'http:' : 'https:') + '//' + u.host;
        } catch {}
      }
    }
    if (!token) {
      token = readStore(sessionStorage, 'sma.workspace.token') || readStore(localStorage, 'sma.workspace.token');
    }
    if (!token) {
      try {
        const profiles = JSON.parse(readStore(localStorage, 'sma.workspace.relay-profiles') || '[]');
        for (const p of profiles) {
          const t = readStore(sessionStorage, 'sma.workspace.profile-token.' + p.id) || readStore(localStorage, 'sma.workspace.profile-token.' + p.id);
          if (t) { token = t; break; }
        }
      } catch {}
    }
    if (!relayOrigin || !token) return null;
    return { url: customEndpoint || (relayOrigin + '/quota/api/v1/summary'), token };
  }

  function positionPopover() {
    if (popover.hidden) return;
    const rect = pill.getBoundingClientRect();
    const w = popover.offsetWidth || 320;
    const h = popover.offsetHeight || 220;
    const left = Math.max(8, Math.min(rect.left, innerWidth - w - 8));
    const top = Math.max(8, rect.top - h - 8);
    popover.style.left = left + 'px';
    popover.style.top = top + 'px';
  }

  function renderPopover() {
    popover.replaceChildren();
    const head = document.createElement('div');
    head.className = 'qp-head';
    const title = document.createElement('strong');
    title.textContent = 'Coding Plan 额度';
    const refreshBtn = document.createElement('button');
    refreshBtn.type = 'button';
    refreshBtn.textContent = '刷新';
    refreshBtn.onclick = () => { void refresh(); };
    head.append(title, refreshBtn);
    popover.append(head);

    const accounts = latestSummary?.accounts || [];
    if (!accounts.length) {
      const empty = document.createElement('div');
      empty.className = 'qp-meta';
      empty.textContent = '暂无已上报的账号额度。';
      popover.append(empty);
      return;
    }
    for (const a of accounts) {
      const card = document.createElement('div');
      card.className = 'qp-card';
      const t = document.createElement('div');
      t.className = 'qp-title';
      const name = document.createElement('span');
      name.textContent = a.account_label + (a.plan ? ' (' + a.plan + ')' : '');
      const meta = document.createElement('span');
      meta.className = 'qp-meta';
      meta.textContent = (a.reporter || '') + (a.stale ? ' · 已过期' : '');
      t.append(name, meta);
      card.append(t);
      for (const m of a.models || []) {
        const row = document.createElement('div');
        row.className = 'qp-row';
        const left = document.createElement('span');
        left.textContent = m.model;
        const pct = m.remaining_pct;
        const right = document.createElement('span');
        right.textContent = (pct != null ? pct + '%' : '—') + (m.reset_in_text ? ' · ' + m.reset_in_text + '后重置' : '');
        row.append(left, right);
        const bar = document.createElement('div');
        bar.className = 'qp-bar' + (pct != null && pct <= 0 ? ' empty' : pct != null && pct < 20 ? ' low' : '');
        const fill = document.createElement('i');
        fill.style.width = (pct != null ? Math.max(0, Math.min(100, pct)) : 0) + '%';
        bar.append(fill);
        card.append(row, bar);
      }
      popover.append(card);
    }
    positionPopover();
  }

  function applySummary(data) {
    latestSummary = data;
    if (!data || !data.count) {
      pill.hidden = true;
      return;
    }
    const hasExhausted = (data.alerts || []).some(a => a.kind === 'exhausted');
    const hasLow = (data.alerts || []).some(a => a.kind === 'low' || a.kind === 'stale');
    pill.dataset.level = hasExhausted ? 'exhausted' : hasLow ? 'warning' : 'ok';
    pill.textContent = '额度: ' + (data.compact_text || (data.count + ' 个账号'));
    pill.title = 'Coding Plan 额度 · ' + (data.compact_text || '') + '（点击查看详情）';
    pill.hidden = false;
    if (!popover.hidden) renderPopover();
  }

  async function refresh() {
    const cfg = resolveConfig();
    if (!cfg) return null;
    try {
      const res = await fetch(cfg.url, { headers: { Authorization: 'Bearer ' + cfg.token } });
      if (!res.ok) return null;
      const data = await res.json();
      applySummary(data);
      return data;
    } catch {
      return null;
    }
  }

  pill.onclick = () => {
    const show = popover.hidden;
    popover.hidden = !show;
    pill.setAttribute('aria-expanded', String(show));
    if (show) { renderPopover(); void refresh(); }
  };
  document.addEventListener('click', event => {
    if (!popover.hidden && !event.target.closest('#quota-popover,#quota-status-pill')) {
      popover.hidden = true;
      pill.setAttribute('aria-expanded', 'false');
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !popover.hidden) {
      popover.hidden = true;
      pill.setAttribute('aria-expanded', 'false');
    }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) void refresh(); });
  addEventListener('resize', positionPopover);

  setTimeout(() => { void refresh(); }, 2500);
  setInterval(() => { if (!document.hidden) void refresh(); }, 60000);

  window.smaQuota = {
    refresh,
    getSummary: () => latestSummary,
    setEndpoint: (url, token = '') => { customEndpoint = url || ''; if (token) customToken = token; },
  };
})();
