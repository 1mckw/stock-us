# stock-us

NDX100 / DJI30 / CRYPTO10 日線掃描器：四點成線趨勢線、Creek / Ice，可存 Chartpack。

- 股票：Yahoo 日線（先 `5y`，失敗再 `10y`）
- 加密貨幣：Bybit USDT 永續（`BTCUSDT` 等前 10 檔，不含穩定幣）
- Chartpack：最多最近 1000 根、不存成交量；預覽預設 400 根，右側留 50 根空白
- 圖表站 Chartpack 只畫進畫面的卡；「過去訊號」點擊後才計算

## 本機執行

```bash
python server.py
```

瀏覽器開啟 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)

- `server.py`：靜態頁面、Yahoo／Bybit 代理、Nasdaq 成分股、Chartpack 存檔（`ndx100-` / `dji30-` / `crypto30-YYYY-MM-DD.json`）
- `ndx100-scanner.html`：掃描與圖表 UI（含手機版面）
- `scan.py`：無介面掃描（與網頁同一套規則）

```bash
python scan.py --index both
```

## GitHub Actions / Pages

倉庫：<https://github.com/1mckw/stock-us>

在 GitHub 跑 **Actions → Scan → Run workflow**，會掃描 NDX100 + DJI30 + CRYPTO10 並更新網站。

每 4 小時自動一次（UTC 整點：0/4/8/12/16/20，掃描 + 更新網站）。

- 表格：[LATEST.md](https://github.com/1mckw/stock-us/blob/main/LATEST.md)
- 圖表站：[https://1mckw.github.io/stock-us/](https://1mckw.github.io/stock-us/)

第一次請到倉庫 **Settings → Pages → Source: GitHub Actions**。環境 `github-pages` 若出現等待審核，按 Approve。
