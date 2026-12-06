"""Lightweight relay-side Coding Plan quota aggregation and streaming service."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import threading
import time
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 256 * 1024
MAX_ACCOUNTS = 64
MAX_MODELS = 32
DEFAULT_TTL_SECONDS = 600
LOW_PCT_THRESHOLD = 20.0
FORBIDDEN_KEYS = frozenset({'token', 'api_key', 'apikey', 'cookie', 'cookies', 'password', 'secret', 'authorization'})
SAFE_KEY_RE = re.compile(r'^[A-Za-z0-9_.:@/-]{1,96}$')


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _format_countdown(seconds: int | None) -> str:
    if seconds is None:
        return ''
    if seconds <= 0:
        return '即将重置'
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f'{days}d{hours}h' if hours else f'{days}d'
    if hours > 0:
        return f'{hours}h{minutes}m' if minutes else f'{hours}h'
    return f'{max(1, minutes)}m'


def _has_forbidden_key(obj) -> bool:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in FORBIDDEN_KEYS or _has_forbidden_key(value):
                return True
    elif isinstance(obj, list):
        return any(_has_forbidden_key(item) for item in obj)
    return False


def _sanitize_model(item: dict) -> dict:
    if not isinstance(item, dict):
        raise ValueError('Each model entry must be an object')
    model = str(item.get('model') or '').strip()[:64]
    if not model:
        raise ValueError('Model name is required')
    pct = item.get('remaining_pct')
    if pct is not None:
        pct = round(max(0.0, min(100.0, float(pct))), 1)
    remaining = item.get('remaining')
    limit = item.get('limit')
    if remaining is not None:
        remaining = float(remaining)
    if limit is not None:
        limit = float(limit)
    if pct is None and remaining is not None and limit and limit > 0:
        pct = round(max(0.0, min(100.0, remaining / limit * 100.0)), 1)
    unit = str(item.get('unit') or '').strip()[:24]
    reset_dt = _parse_iso(item.get('reset_at'))
    return {
        'model': model,
        'remaining_pct': pct,
        'remaining': remaining,
        'limit': limit,
        'unit': unit,
        'reset_at': _format_iso(reset_dt) if reset_dt else '',
    }


def _sanitize_account(item: dict, default_reporter: str, now: datetime) -> dict:
    if not isinstance(item, dict):
        raise ValueError('Each account entry must be an object')
    if _has_forbidden_key(item):
        raise ValueError('Private credentials must not be sent in quota reports')
    account_key = str(item.get('account_key') or '').strip()
    if not SAFE_KEY_RE.fullmatch(account_key):
        raise ValueError('Invalid account_key')
    provider = str(item.get('provider') or account_key.split(':', 1)[0]).strip()[:32]
    label = str(item.get('account_label') or account_key).strip()[:64]
    plan = str(item.get('plan') or '').strip()[:32]
    reporter = str(item.get('reporter') or default_reporter or 'unknown').strip()[:48]
    reported_dt = _parse_iso(item.get('reported_at')) or now
    ttl = item.get('ttl_seconds', DEFAULT_TTL_SECONDS)
    try:
        ttl = max(30, min(86400, int(ttl)))
    except (TypeError, ValueError):
        ttl = DEFAULT_TTL_SECONDS
    status = str(item.get('status') or 'ok').strip().lower()
    if status not in {'ok', 'warning', 'exhausted', 'error'}:
        status = 'ok'
    raw_models = item.get('models') or []
    if not isinstance(raw_models, list) or len(raw_models) > MAX_MODELS:
        raise ValueError('Invalid models list')
    models = [_sanitize_model(m) for m in raw_models]
    note = str(item.get('note') or '').strip()[:200]
    return {
        'account_key': account_key,
        'provider': provider,
        'account_label': label,
        'plan': plan,
        'reporter': reporter,
        'reported_at': _format_iso(reported_dt),
        'ttl_seconds': ttl,
        'status': status,
        'models': models,
        'note': note,
    }


class QuotaStore:
    """Thread-safe, persisted store for multi-host Coding Plan quota snapshots."""

    def __init__(self, state_file: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._state_file = state_file
        self._accounts: dict[str, dict] = {}
        self._subscribers: set[queue.Queue] = set()
        self._load()

    def _load(self) -> None:
        if not self._state_file or not self._state_file.is_file():
            return
        try:
            raw = json.loads(self._state_file.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and isinstance(raw.get('accounts'), dict):
                self._accounts = {
                    k: v for k, v in raw['accounts'].items()
                    if isinstance(k, str) and SAFE_KEY_RE.fullmatch(k) and isinstance(v, dict)
                }
        except (OSError, ValueError):
            self._accounts = {}

    def _save_locked(self) -> None:
        if not self._state_file:
            return
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_file.with_suffix(self._state_file.suffix + '.tmp')
        tmp.write_text(json.dumps({'accounts': self._accounts}, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, self._state_file)

    def report(self, payload: dict, *, now: datetime | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ValueError('JSON object required')
        if _has_forbidden_key(payload):
            raise ValueError('Private credentials must not be sent in quota reports')
        reporter = str(payload.get('reporter') or 'unknown').strip()[:48]
        items = payload.get('accounts')
        if not isinstance(items, list) or not items or len(items) > MAX_ACCOUNTS:
            raise ValueError('accounts must be a non-empty list')
        ts = now or datetime.now(timezone.utc)
        sanitized = [_sanitize_account(item, reporter, ts) for item in items]
        accepted = 0
        ignored = 0
        with self._lock:
            for entry in sanitized:
                key = entry['account_key']
                existing = self._accounts.get(key)
                if existing is None and len(self._accounts) >= MAX_ACCOUNTS:
                    raise ValueError('Account limit reached')
                if existing is not None:
                    old_dt = _parse_iso(existing.get('reported_at'))
                    new_dt = _parse_iso(entry['reported_at'])
                    if old_dt and new_dt and new_dt < old_dt:
                        ignored += 1
                        continue
                self._accounts[key] = entry
                accepted += 1
            if accepted:
                self._save_locked()
            summary = self._summary_locked(ts)
            if accepted:
                self._broadcast_locked(summary)
        return {'ok': True, 'accepted': accepted, 'ignored': ignored, 'total_accounts': len(summary['accounts'])}

    def delete(self, account_key: str, *, now: datetime | None = None) -> bool:
        ts = now or datetime.now(timezone.utc)
        with self._lock:
            removed = self._accounts.pop(account_key, None) is not None
            if removed:
                self._save_locked()
                self._broadcast_locked(self._summary_locked(ts))
            return removed

    def summary(self, *, now: datetime | None = None) -> dict:
        ts = now or datetime.now(timezone.utc)
        with self._lock:
            return self._summary_locked(ts)

    def _summary_locked(self, now: datetime) -> dict:
        accounts = []
        alerts = []
        latest_dt: datetime | None = None
        for entry in self._accounts.values():
            rep_dt = _parse_iso(entry.get('reported_at'))
            age_s = max(0, int((now - rep_dt).total_seconds())) if rep_dt else None
            stale = age_s is not None and age_s > int(entry.get('ttl_seconds', DEFAULT_TTL_SECONDS))
            if rep_dt and (latest_dt is None or rep_dt > latest_dt):
                latest_dt = rep_dt
            models_out = []
            pcts = []
            soonest_reset: int | None = None
            for m in entry.get('models', []):
                reset_dt = _parse_iso(m.get('reset_at'))
                reset_in = int((reset_dt - now).total_seconds()) if reset_dt else None
                if reset_in is not None and (soonest_reset is None or reset_in < soonest_reset):
                    soonest_reset = reset_in
                if m.get('remaining_pct') is not None:
                    pcts.append(float(m['remaining_pct']))
                models_out.append({
                    **m,
                    'reset_in_seconds': reset_in,
                    'reset_in_text': _format_countdown(reset_in),
                })
            min_pct = min(pcts) if pcts else None
            eff_status = entry.get('status', 'ok')
            if eff_status == 'ok' and min_pct is not None:
                if min_pct <= 0:
                    eff_status = 'exhausted'
                elif min_pct < LOW_PCT_THRESHOLD:
                    eff_status = 'warning'
            enriched = {
                **entry,
                'age_seconds': age_s,
                'stale': stale,
                'min_remaining_pct': min_pct,
                'soonest_reset_seconds': soonest_reset,
                'soonest_reset_text': _format_countdown(soonest_reset),
                'effective_status': eff_status,
                'models': models_out,
            }
            accounts.append(enriched)
            if stale:
                alerts.append({'account_key': entry['account_key'], 'account_label': entry['account_label'],
                               'kind': 'stale', 'message': f"{entry['account_label']} 已超过 {entry['ttl_seconds']}s 未上报"})
            elif eff_status == 'exhausted':
                alerts.append({'account_key': entry['account_key'], 'account_label': entry['account_label'],
                               'kind': 'exhausted', 'message': f"{entry['account_label']} 额度已耗尽"})
            elif eff_status == 'warning':
                alerts.append({'account_key': entry['account_key'], 'account_label': entry['account_label'],
                               'kind': 'low', 'message': f"{entry['account_label']} 剩余 {min_pct:.0f}%"})

        accounts.sort(key=lambda a: (
            a['stale'],
            a['min_remaining_pct'] if a['min_remaining_pct'] is not None else 999.0,
            a['account_label'].lower(),
        ))
        compact_parts = []
        for a in accounts[:4]:
            pct_text = f"{a['min_remaining_pct']:.0f}%" if a['min_remaining_pct'] is not None else a['effective_status']
            reset_text = f"({a['soonest_reset_text']})" if a['soonest_reset_text'] else ''
            stale_mark = '!' if a['stale'] else ''
            compact_parts.append(f"{a['account_label']} {pct_text}{reset_text}{stale_mark}")
        return {
            'ok': True,
            'updated_at': _format_iso(latest_dt) if latest_dt else '',
            'server_time': _format_iso(now),
            'count': len(accounts),
            'compact_text': ' · '.join(compact_parts),
            'alerts': alerts,
            'accounts': accounts,
        }

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=8)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast_locked(self, summary: dict) -> None:
        encoded = json.dumps(summary, ensure_ascii=False)
        for q in list(self._subscribers):
            try:
                q.put_nowait(encoded)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(encoded)
                except queue.Full:
                    pass


DASHBOARD_HTML = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Coding Plan 额度看板</title>
<style>
:root{color-scheme:dark;font-family:"Segoe UI",system-ui,sans-serif;background:#121212;color:#e5e5e5}
body{margin:0;padding:20px;max-width:960px;margin-inline:auto}
header{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
input,button{background:#1e1e1e;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:6px 10px;font:inherit}
button{cursor:pointer}button:hover{background:#2a2a2a}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}
.card{background:#1a1a1a;border:1px solid #2e2e2e;border-radius:8px;padding:12px}
.card.stale{opacity:.65;border-style:dashed}.card.warning{border-color:#b8860b}.card.exhausted{border-color:#a33}
.head{display:flex;justify-content:space-between;gap:8px;margin-bottom:8px}
.meta{font-size:12px;color:#999}.model{margin:8px 0}.row{display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px}
.bar{height:6px;background:#2b2b2b;border-radius:3px;overflow:hidden}.bar>i{display:block;height:100%;background:#4caf50}
.bar.low>i{background:#e0a020}.bar.empty>i{background:#d9534f}
</style></head><body>
<header><strong>Coding Plan 额度看板</strong><input id="tok" type="password" placeholder="输入访问 Token"><button id="go">连接刷新</button><span id="st" class="meta"></span></header>
<div id="grid" class="grid"></div>
<script>
const $=id=>document.getElementById(id);
let timer=0;
function render(data){
  $('st').textContent='账号 '+data.count+' · 更新 '+(data.updated_at||'暂无');
  $('grid').replaceChildren(...(data.accounts||[]).map(a=>{
    const card=document.createElement('div');
    card.className='card'+(a.stale?' stale':'')+(a.effective_status==='warning'?' warning':'')+(a.effective_status==='exhausted'?' exhausted':'');
    const head=document.createElement('div');head.className='head';
    const title=document.createElement('strong');title.textContent=a.account_label+(a.plan?' ('+a.plan+')':'');
    const src=document.createElement('span');src.className='meta';src.textContent=a.reporter+(a.stale?' · 过期':'');
    head.append(title,src);card.append(head);
    for(const m of a.models||[]){
      const wrap=document.createElement('div');wrap.className='model';
      const row=document.createElement('div');row.className='row';
      const left=document.createElement('span');left.textContent=m.model;
      const pct=m.remaining_pct;
      const right=document.createElement('span');
      right.textContent=(pct!=null?pct+'%':'—')+(m.reset_in_text?' · '+m.reset_in_text+'重置':'');
      row.append(left,right);
      const bar=document.createElement('div');bar.className='bar'+(pct!=null&&pct<=0?' empty':pct!=null&&pct<20?' low':'');
      const fill=document.createElement('i');fill.style.width=(pct!=null?Math.max(0,Math.min(100,pct)):0)+'%';
      bar.append(fill);wrap.append(row,bar);card.append(wrap);
    }
    if(a.note){const n=document.createElement('div');n.className='meta';n.textContent=a.note;card.append(n);}
    return card;
  }));
}
async function load(){
  const tok=$('tok').value.trim();if(!tok)return;
  sessionStorage.setItem('sma.quota.token',tok);
  const res=await fetch(new URL('api/v1/summary',location.href),{headers:{Authorization:'Bearer '+tok}});
  if(!res.ok){$('st').textContent='鉴权失败 ('+res.status+')';return;}
  render(await res.json());
}
$('tok').value=sessionStorage.getItem('sma.quota.token')||'';
$('go').onclick=()=>{load();clearInterval(timer);timer=setInterval(load,30000);};
if($('tok').value)$('go').click();
</script></body></html>'''


def load_tokens(token_file: Path | None, inline_tokens: list[str] | None = None) -> tuple[set[str], set[str]]:
    write_tokens: set[str] = set()
    read_tokens: set[str] = set()
    for t in inline_tokens or []:
        t = t.strip()
        if t:
            write_tokens.add(t)
            read_tokens.add(t)
    if token_file and token_file.is_file():
        text = token_file.read_text(encoding='utf-8-sig').strip()
        if text.startswith('{'):
            data = json.loads(text)
            for t in data.get('write_tokens', []):
                if isinstance(t, str) and t.strip():
                    write_tokens.add(t.strip())
            for t in data.get('read_tokens', []):
                if isinstance(t, str) and t.strip():
                    read_tokens.add(t.strip())
            read_tokens |= write_tokens
        else:
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith('#'):
                    write_tokens.add(line)
                    read_tokens.add(line)
    return write_tokens, read_tokens


def make_handler(store: QuotaStore, write_tokens: set[str], read_tokens: set[str]):
    def _authorized(header: str, allowed: set[str]) -> bool:
        if not header.startswith('Bearer '):
            return False
        offered = header[7:].strip()
        return bool(offered) and any(hmac.compare_digest(offered, tok) for tok in allowed)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            return

        def _norm_path(self) -> str:
            path = urlsplit(self.path).path
            if path == '/quota':
                return '/'
            if path.startswith('/quota/'):
                return path[len('/quota'):]
            return path

        def _cors(self) -> None:
            origin = self.headers.get('Origin')
            if origin:
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Vary', 'Origin')
                self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type')
                self.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS')

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self._cors()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_GET(self) -> None:
            path = self._norm_path()
            if path == '/health':
                self._send_json(200, {'ok': True, 'role': 'quota', 'accounts': store.summary()['count']})
                return
            if path in ('/', '/index.html'):
                raw = DASHBOARD_HTML.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == '/api/v1/summary':
                if not _authorized(self.headers.get('Authorization', ''), read_tokens):
                    self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                    return
                self._send_json(200, store.summary())
                return
            if path == '/api/v1/stream':
                if not _authorized(self.headers.get('Authorization', ''), read_tokens):
                    self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                    return
                self.send_response(200)
                self._cors()
                self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'keep-alive')
                self.end_headers()
                q = store.subscribe()
                try:
                    initial = json.dumps(store.summary(), ensure_ascii=False)
                    self.wfile.write(f'event: summary\ndata: {initial}\n\n'.encode('utf-8'))
                    self.wfile.flush()
                    while True:
                        try:
                            payload = q.get(timeout=25)
                            self.wfile.write(f'event: summary\ndata: {payload}\n\n'.encode('utf-8'))
                        except queue.Empty:
                            self.wfile.write(b': keepalive\n\n')
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                finally:
                    store.unsubscribe(q)
                return
            self._send_json(404, {'ok': False, 'error': 'not_found'})

        def do_POST(self) -> None:
            path = self._norm_path()
            if path != '/api/v1/report':
                self._send_json(404, {'ok': False, 'error': 'not_found'})
                return
            if not _authorized(self.headers.get('Authorization', ''), write_tokens):
                self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                return
            try:
                length = int(self.headers.get('Content-Length') or '0')
            except ValueError:
                self._send_json(400, {'ok': False, 'error': 'invalid_length'})
                return
            if length <= 0 or length > MAX_BODY_BYTES:
                self._send_json(413, {'ok': False, 'error': 'payload_too_large'})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                result = store.report(payload)
            except (UnicodeError, ValueError) as exc:
                self._send_json(400, {'ok': False, 'error': str(exc)})
                return
            self._send_json(200, result)

        def do_DELETE(self) -> None:
            path = self._norm_path()
            if not path.startswith('/api/v1/accounts/'):
                self._send_json(404, {'ok': False, 'error': 'not_found'})
                return
            if not _authorized(self.headers.get('Authorization', ''), write_tokens):
                self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                return
            key = unquote(path[len('/api/v1/accounts/'):])
            if not SAFE_KEY_RE.fullmatch(key):
                self._send_json(400, {'ok': False, 'error': 'invalid_account_key'})
                return
            removed = store.delete(key)
            self._send_json(200 if removed else 404, {'ok': removed, 'account_key': key})

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('QUOTA_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('QUOTA_PORT', '18825')))
    parser.add_argument('--state-file', type=Path, default=Path(os.environ.get('QUOTA_STATE_FILE', '/var/lib/supermono-quota/state.json')))
    parser.add_argument('--token-file', type=Path, default=Path(os.environ['QUOTA_TOKEN_FILE']) if os.environ.get('QUOTA_TOKEN_FILE') else None)
    parser.add_argument('--token', action='append', default=[])
    args = parser.parse_args(argv)
    write_tokens, read_tokens = load_tokens(args.token_file, args.token)
    if not write_tokens:
        raise SystemExit('At least one token (--token-file or --token) is required')
    store = QuotaStore(args.state_file)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store, write_tokens, read_tokens))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
