"""Periodic or one-shot Coding Plan quota reporter for designated computers."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def read_token(token_file: Path | None, token: str = '') -> str:
    if token.strip():
        return token.strip()
    if token_file and token_file.is_file():
        for line in token_file.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                return line
    raise ValueError('A valid --token or --token-file is required')


def load_accounts(*, input_file: Path | None = None, command: str = '') -> list[dict]:
    if command:
        proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60, check=True)
        raw = json.loads(proc.stdout)
    elif input_file:
        raw = json.loads(input_file.read_text(encoding='utf-8-sig'))
    else:
        raw = json.loads(sys.stdin.read())
    if isinstance(raw, dict) and isinstance(raw.get('accounts'), list):
        return raw['accounts']
    if isinstance(raw, list):
        return raw
    raise ValueError('Collector output must be a JSON list of accounts or {"accounts": [...]}')


def push_report(url: str, token: str, reporter: str, accounts: list[dict], *, timeout: float = 15.0) -> dict:
    now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    normalized = []
    for item in accounts:
        entry = dict(item)
        entry.setdefault('reported_at', now)
        normalized.append(entry)
    body = json.dumps({'reporter': reporter, 'accounts': normalized}, ensure_ascii=False).encode('utf-8')
    req = Request(url, data=body, method='POST', headers={
        'Authorization': 'Bearer ' + token,
        'Content-Type': 'application/json; charset=utf-8',
    })
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='https://117.50.48.22/quota/api/v1/report')
    parser.add_argument('--token', default='')
    parser.add_argument('--token-file', type=Path, default=Path.home() / '.supermonoagent' / 'token.txt')
    parser.add_argument('--reporter', default=platform.node() or 'unknown')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--input', type=Path, help='JSON file containing accounts list or {"accounts":[...]}')
    source.add_argument('--command', default='', help='Local collector command printing accounts JSON to stdout')
    parser.add_argument('--interval', type=int, default=0, help='Repeat every N seconds (0 = one-shot)')
    args = parser.parse_args(argv)
    token = read_token(args.token_file, args.token)

    def run_once() -> None:
        accounts = load_accounts(input_file=args.input, command=args.command)
        res = push_report(args.url, token, args.reporter, accounts)
        print(json.dumps(res, ensure_ascii=False), flush=True)

    if args.interval <= 0:
        run_once()
        return
    while True:
        try:
            run_once()
        except (OSError, ValueError, HTTPError, URLError, subprocess.SubprocessError) as exc:
            print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False), file=sys.stderr, flush=True)
        time.sleep(max(15, args.interval))


if __name__ == '__main__':
    main()
