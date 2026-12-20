#!/usr/bin/env python3
"""Local server for NDX100 scanner — serves HTML, proxies Yahoo, saves chartpacks."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parent
PACKS_DIR = ROOT / "chartpacks"
PORT = 8765
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 道瓊 30 成分股（2025-11 調整後 · NVDA 取代 INTC、AMZN 取代 WBA）
DJI30_SYMBOLS = [
    "AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
    "DOW", "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM",
    "MRK", "MSFT", "NKE", "NVDA", "PG", "TRV", "UNH", "V", "VZ", "WMT",
]

# Crypto top 10 by market cap, no stablecoins. Bybit USDT linear (2026-12).
CRYPTO30_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT",
    "TRXUSDT", "HYPEUSDT", "ZECUSDT", "DOGEUSDT", "XMRUSDT",
]


def is_crypto_symbol(symbol: str) -> bool:
    s = str(symbol or "").upper()
    return s.endswith("USDT") or s.endswith("-USD")


def to_bybit_symbol(symbol: str) -> str:
    s = re.sub(r"\d+", "", str(symbol or "").upper().replace("-", ""))
    if s.endswith("USDT"):
        return s
    if s.endswith("USD"):
        return s[:-3] + "USDT"
    return s + "USDT" if s else s


def fetch_binance_as_bybit(pair: str) -> dict:
    url = f"https://api.binance.com/api/v3/klines?symbol={pair}&interval=1d&limit=1000"
    rows = json.loads(http_get(url, timeout=40).decode("utf-8"))
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"binance {pair}: empty kline")
    lst = []
    for row in reversed(rows):
        if not row or len(row) < 5:
            continue
        lst.append([str(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4])])
    if len(lst) < 50:
        raise RuntimeError(f"binance {pair}: too few bars")
    return {"retCode": 0, "retMsg": "OK", "result": {"symbol": pair, "category": "linear", "list": lst}}


def fetch_bybit_kline(symbol: str) -> dict:
    """USDT daily klines: Bybit linear, then Bybit mirror, then Binance (GitHub Actions often 403s api.bybit.com)."""
    pair = to_bybit_symbol(symbol)
    last: Exception | None = None
    bybit_headers = {"Referer": "https://www.bybit.com/", "Origin": "https://www.bybit.com"}
    for host in ("https://api.bybit.com", "https://api.bytick.com"):
        url = f"{host}/v5/market/kline?category=linear&symbol={pair}&interval=D&limit=1000"
        try:
            data = json.loads(http_get(url, timeout=40, extra_headers=bybit_headers).decode("utf-8"))
            if data.get("retCode") != 0:
                last = RuntimeError(f"bybit {pair}: {data.get('retMsg') or 'error'}")
                continue
            if not ((data.get("result") or {}).get("list")):
                last = RuntimeError(f"bybit {pair}: empty kline")
                continue
            return data
        except Exception as e:
            last = e
            continue
    try:
        return fetch_binance_as_bybit(pair)
    except Exception as e:
        raise last or e


def bybit_to_yahoo_chart(payload: dict, symbol: str) -> dict:
    pair = to_bybit_symbol(symbol)
    rows = list(reversed((payload.get("result") or {}).get("list") or []))
    ts, o, h, l, c = [], [], [], [], []
    for row in rows:
        if not row or len(row) < 5:
            continue
        ts.append(int(int(row[0]) // 1000))
        o.append(float(row[1]))
        h.append(float(row[2]))
        l.append(float(row[3]))
        c.append(float(row[4]))
    return {
        "chart": {
            "result": [{
                "meta": {"symbol": pair, "dataGranularity": "1d", "exchangeName": "BYBIT"},
                "timestamp": ts,
                "indicators": {"quote": [{"open": o, "high": h, "low": l, "close": c}]},
            }]
        }
    }


def fetch_ndx100_symbols() -> list[str]:
    """Nasdaq-100 members from Yahoo quoteSummary components (needs a crumb cookie)."""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

    def _open(url: str, timeout: int = 12, accept: str = "*/*") -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return e.read()
            raise

    _open("https://fc.yahoo.com", timeout=8)
    crumb = _open("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=8).decode().strip()
    if not crumb or crumb.startswith("{") or crumb.startswith("<"):
        raise RuntimeError("yahoo crumb missing")
    url = (
        "https://query1.finance.yahoo.com/v10/finance/quoteSummary/%5ENDX"
        f"?modules=components&formatted=false&crumb={quote(crumb)}"
    )
    data = json.loads(_open(url, accept="application/json").decode())
    rows = (
        (((data.get("quoteSummary") or {}).get("result") or [{}])[0].get("components") or {}).get("components")
        or []
    )
    syms = sorted({
        str(s).upper()
        for s in rows
        if isinstance(s, str) and s[:1].isalpha() and not s.startswith("^")
    })
    if len(syms) < 50:
        raise RuntimeError(f"yahoo ndx components {len(syms)}")
    return syms


def http_get(url: str, timeout: int = 30, extra_headers: dict | None = None) -> bytes:
    headers = {"User-Agent": UA, "Accept": "application/json,*/*"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def ensure_packs_dir() -> None:
    PACKS_DIR.mkdir(parents=True, exist_ok=True)


INDEX_PREFIXES = ("ndx100", "dji30", "crypto30")
INDEX_LABELS = {"ndx100": "NDX100", "dji30": "DJI30", "crypto30": "CRYPTO10"}
INDEX_STEM_RE = re.compile(r"^(ndx100|dji30|crypto30)-(\d{4}-\d{2}-\d{2})$")
JSON_SEP = (",", ":")


def dumps_compact(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=JSON_SEP).encode("utf-8")


def strip_bar_volume(row: dict) -> dict:
    bars = row.get("bars")
    if not isinstance(bars, list):
        return row
    out = dict(row)
    out["bars"] = [{k: b[k] for k in ("t", "o", "h", "l", "c") if k in b} if isinstance(b, dict) else b for b in bars]
    return out


def pack_path(date: str) -> Path:
    return PACKS_DIR / f"{date}.json"


def index_pack_path(index: str, date: str) -> Path:
    return PACKS_DIR / f"{index}-{date}.json"


def row_index_keys(row: dict, fallback: str | None) -> list[str]:
    keys: list[str] = []
    idx = row.get("index")
    if idx in INDEX_PREFIXES:
        keys.append(idx)
    for i in row.get("indexes") or []:
        if i in INDEX_PREFIXES and i not in keys:
            keys.append(i)
    if not keys and fallback in INDEX_PREFIXES:
        keys.append(fallback)
    return keys


def write_index_packs(date: str, body: dict) -> tuple[list[str], int]:
    """Write ndx100-/dji30-/crypto30-DATE.json only — never YYYY-MM-DD.json."""
    fallback = body.get("index") if body.get("index") in INDEX_PREFIXES else None
    buckets: dict[str, list] = {i: [] for i in INDEX_PREFIXES}
    for row in body.get("results") or []:
        if not isinstance(row, dict):
            continue
        keys = row_index_keys(row, fallback)
        if not keys:
            continue
        for i in keys:
            copy = strip_bar_volume(dict(row))
            copy["index"] = i
            copy["indexes"] = keys
            buckets[i].append(copy)

    written: list[str] = []
    total = 0
    for index in INDEX_PREFIXES:
        rows = buckets[index]
        if not rows:
            continue
        pack = {
            "date": date,
            "index": index,
            "indexLabel": INDEX_LABELS[index],
            "savedAt": body.get("savedAt"),
            "count": sum(1 for r in rows if r.get("bars")),
            "results": rows,
        }
        raw = dumps_compact(pack)
        index_pack_path(index, date).write_bytes(raw)
        written.append(f"{index}-{date}.json")
        total += len(raw)

    legacy = pack_path(date)
    if legacy.exists():
        legacy.unlink()
    return written, total


def list_pack_dates() -> list[str]:
    ensure_packs_dir()
    dates: set[str] = set()
    for p in PACKS_DIR.glob("*.json"):
        if DATE_RE.match(p.stem):
            dates.add(p.stem)
            continue
        m = INDEX_STEM_RE.match(p.stem)
        if m:
            dates.add(m.group(2))
    return sorted(dates, reverse=True)


def load_pack_for_date(date: str) -> bytes | None:
    """Serve a local date pack, or merge scan.py index files the way GitHub Pages does."""
    legacy = pack_path(date)
    if legacy.exists():
        return legacy.read_bytes()

    by_sym: dict[str, dict] = {}
    merged: dict | None = None
    for index in INDEX_PREFIXES:
        fp = index_pack_path(index, date)
        if not fp.exists():
            continue
        part = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(part, dict):
            continue
        merged = merged or dict(part)
        for row in part.get("results") or []:
            if not isinstance(row, dict):
                continue
            symbol = row.get("symbol")
            if not symbol:
                continue
            idx = row.get("index") or part.get("index") or index
            indexes = list(row.get("indexes") or ([idx] if idx else []))
            prev = by_sym.get(symbol)
            if not prev:
                copy = dict(row)
                copy["indexes"] = indexes
                if idx:
                    copy["index"] = idx
                by_sym[symbol] = copy
                continue
            prev["indexes"] = list(dict.fromkeys([*(prev.get("indexes") or []), *indexes]))
            if not prev.get("bars") and row.get("bars"):
                prev["bars"] = row["bars"]
                prev["analysis"] = row.get("analysis")
                prev["error"] = row.get("error")

    if not merged and not by_sym:
        return None
    out = merged or {"date": date, "results": []}
    out["date"] = date
    out["results"] = list(by_sym.values())
    out["count"] = len(out["results"])
    out["indexes"] = [i for i in INDEX_PREFIXES if index_pack_path(i, date).exists()]
    return dumps_compact(out)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {args[0]}")

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, *")

    def _json(self, code: int, obj) -> None:
        raw = dumps_compact(obj)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def _bytes(self, code: int, data: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return None
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html", "/ndx100-scanner.html"):
            fp = ROOT / "ndx100-scanner.html"
            self._bytes(200, fp.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/ndx100":
            try:
                syms = fetch_ndx100_symbols()
                self._json(200, {"symbols": syms, "count": len(syms), "source": "yahoo"})
            except Exception as e:
                self._json(502, {"error": str(e)})
            return

        if path == "/api/dji30":
            self._json(200, {"symbols": DJI30_SYMBOLS, "count": len(DJI30_SYMBOLS)})
            return

        if path == "/api/crypto30":
            self._json(200, {"symbols": CRYPTO30_SYMBOLS, "count": len(CRYPTO30_SYMBOLS)})
            return

        if path == "/api/chart":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol") or [""])[0].strip().upper()
            range_ = (qs.get("range") or ["5y"])[0]
            # Yahoo range=max often downsamples to week/month/quarter — prefer 5y (enough for 1000 daily bars)
            if range_ == "max":
                range_ = "5y"
            if not symbol:
                self._json(400, {"error": "symbol required"})
                return
            try:
                if is_crypto_symbol(symbol):
                    payload = fetch_bybit_kline(symbol)
                    raw = dumps_compact(bybit_to_yahoo_chart(payload, symbol))
                    self._bytes(200, raw, "application/json")
                    return
                url = (
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
                    f"?interval=1d&range={range_}&includePrePost=false"
                )
                raw = http_get(url)
                self._bytes(200, raw, "application/json")
            except urllib.error.HTTPError as e:
                host = "bybit" if is_crypto_symbol(symbol) else "yahoo"
                self._json(e.code, {"error": f"{host} HTTP {e.code}"})
            except Exception as e:
                self._json(502, {"error": str(e)})
            return

        if path == "/api/packs":
            self._json(200, {"dates": list_pack_dates()})
            return

        if path.startswith("/api/packs/"):
            date = path[len("/api/packs/") :].strip("/")
            if not DATE_RE.match(date):
                self._json(400, {"error": "invalid date"})
                return
            try:
                raw = load_pack_for_date(date)
            except Exception as e:
                self._json(500, {"error": str(e)})
                return
            if raw is None:
                self._json(404, {"error": "pack not found", "date": date})
                return
            self._bytes(200, raw, "application/json; charset=utf-8")
            return

        if path.startswith("/chartpacks/"):
            name = path[len("/chartpacks/") :].strip("/")
            if not name or "/" in name or "\\" in name:
                self._json(400, {"error": "invalid path"})
                return
            fp = PACKS_DIR / name
            if not fp.is_file() or fp.suffix.lower() != ".json":
                self._json(404, {"error": "not found"})
                return
            self._bytes(200, fp.read_bytes(), "application/json; charset=utf-8")
            return

        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/packs/"):
            date = path[len("/api/packs/") :].strip("/")
            if not DATE_RE.match(date):
                self._json(400, {"error": "invalid date"})
                return
            try:
                body = self._read_json()
            except Exception as e:
                self._json(400, {"error": f"invalid json: {e}"})
                return
            if not isinstance(body, dict):
                self._json(400, {"error": "body must be object"})
                return
            body["date"] = date
            ensure_packs_dir()
            try:
                files, nbytes = write_index_packs(date, body)
                if not files:
                    self._json(400, {"error": "no index rows to save"})
                    return
                self._json(200, {"ok": True, "date": date, "files": files, "bytes": nbytes})
            except Exception as e:
                self._json(500, {"error": str(e)})
            return

        self._json(404, {"error": "not found"})


def main() -> None:
    ensure_packs_dir()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"NDX100 Scanner → http://127.0.0.1:{PORT}/")
    print(f"Chartpacks → {PACKS_DIR}")
    print("Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
