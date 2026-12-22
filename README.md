# ArbiScope — DEXアービトラージBot プロトタイプ

Arbitrum・Base の主要DEXの価格を **各DEXの見積もりコントラクトから実際の注文サイズで** 取得し、
DEX手数料・価格インパクト・ガス代（L2+L1）・CEX手数料を差し引いた **実際に残る純利益** で売買の可否を判定する、
アービトラージBotのプロトタイプです。

- **実データ**：オンチェーン見積もり（Multicall3 で一括取得）、ガス代・L1手数料、Binance / OKX の板、USD/JPY
- **ペーパー執行**：資金・秘密鍵は使いません。実行と判定した機会は、数百ms後に両レッグを実際に再見積もりし、
  本番の取引と同じ条件（最低受取額・利益ガード）で 成功／Revert を判定します
- **検証モード**：実データに模擬の価格ショックを加え、検知 → 実行 → Revert → 自動停止 の流れを確認できます
  （損益は実績ではなく、履歴も通常モードと別に保存されます）

## 構成

```
api/scan.py          Vercel サーバーレス関数（POST /api/scan = 1スキャン）
engine/              Python エンジン（標準ライブラリのみ・外部パッケージ不要）
  scanner.py         1スキャンの処理：市場データ → 見積もり(2段階) → 評価 → リスク → ペーパー執行
  strategy.py        DEX⇄DEX（アトミック）・CEX⇄DEX（ヘッジ型）の損益計算と判定
  paper.py           ペーパー執行（逐次の再見積もり・最低受取額・利益ガード）
  risk.py            日次損失上限・連続Revert・緊急停止（日付はJST）
  rpc.py             RPC自動切替・ヘルス管理・Multicall3 一括取得
  market.py          Binance/OKX の板・VWAP、USD/JPY
  quotes.py / abi.py / keccak.py   各DEXの呼び出しデータ生成とABIエンコード
  registry.py        チェーン・トークン・プール登録（すべて実際に見積もりを取って確認済み）
public/              ダッシュボード（HTML/CSS/JS・ビルド不要）
bot.py               24時間稼働用ランナー（同じエンジンをループ実行）
dev_server.py        ローカル確認用サーバー
tests/               単体テスト（ネットワーク不要）
```

監視対象：2チェーン・6DEX（Uniswap V3 / PancakeSwap V3 / SushiSwap V3 / Camelot V3 / Aerodrome CL / Aerodrome）・14ペア・53プール

## ローカルで確認する

Python 3.9 以上（3.12 推奨）。追加のインストールは不要です。

```bash
python dev_server.py          # → http://localhost:8000
python -m unittest discover -s tests -v
python bot.py --once          # 1スキャンだけ実行してログを表示
python bot.py --interval 5    # 24時間稼働モード（Ctrl+C で停止）
python bot.py --scenario      # 検証モード
```

`bot.py` は `data/trades.jsonl`・`data/alerts.jsonl`・`data/state.*.json` に記録し、再起動しても当日のリスク状態を引き継ぎます。
環境変数 `NOTIFY_WEBHOOK_URL`（Slack / Discord 互換）を設定すると、約定と重要アラートを通知します。
設定はダッシュボードの「戦略設定」で作った `config.json` をそのまま使えます（`python bot.py --config config.json`）。

## Vercel にデプロイする

このフォルダ（`prototype/`）をプロジェクトのルートとしてデプロイします。ビルド設定は不要です。

**A. GitHub 経由**
1. このフォルダを GitHub リポジトリにプッシュ（リポジトリの中にサブフォルダとして置く場合は、Vercel の
   「Root Directory」に `prototype` を指定）
2. Vercel で「Add New → Project」→ リポジトリを選択
3. Framework Preset は **Other**、Build Command・Output Directory は空欄のまま → **Deploy**

**B. Vercel CLI**
```bash
npm i -g vercel
cd prototype
vercel          # 初回はプロジェクト作成の質問に答える（設定はすべて既定値でOK）
vercel --prod   # 本番URLを発行
```

デプロイ後の構成：
- `public/` が静的ファイルとして配信され、`api/scan.py` が Python サーバーレス関数になります
- `vercel.json` で関数を **東京リージョン（hnd1）** に固定しています。Binance API は米国のIPからは利用できないため、
  東京から呼び出す前提です（取得できない場合は OKX → DEX価格の順に自動で切り替わります）
- 公開RPCを既定で使います。専用RPC（Alchemy / QuickNode 等）を使う場合は、Vercel の環境変数に
  `ARBITRUM_RPC_URLS`・`BASE_RPC_URLS`（カンマ区切りで複数可）を設定すると優先して使われます
- クライアントに共有するのは **本番URL**（`vercel --prod` で発行される `*.vercel.app`）です。
  プレビューURLは Vercel のログインが必要な場合があります

うまく動かないとき：
- `PYTHON_ENTRYPOINT_NOT_FOUND` が出る場合：Vercel が Framework Preset を「Python」と自動判定しています。
  `vercel.json` の `"framework": null` でプリセットを「Other」に固定しているので、最新の `vercel.json` で再デプロイしてください
  （ダッシュボードの Settings → Build and Deployment → Framework Preset を「Other」にしても同じです）
- デプロイ時にリージョン指定でエラーになる場合は、`vercel.json` の `"regions"` の行を削除して再デプロイしてください
- 画面上部に「スキャンに失敗しています」と出る場合は、Vercel の「Logs」で `/api/scan` のエラー内容を確認できます

## API

`POST /api/scan`

```json
{ "settings": { "lot_jpy": 150000, "min_net_profit_jpy": 30, "mode": "live" },
  "state": { "...前回のレスポンスの state..." },
  "command": null }
```

`command` は `"halt"`（緊急停止）・`"resume"`（再開）・`"reset_day"`（当日カウンターのリセット）。
レスポンスには、ペアごとの全プールの実効価格・最良ルートと損益内訳・判定理由・ペーパー約定・リスク状態・
RPC/取引所の接続状態・処理時間が含まれます。エンジンはステートレスで、リスク状態は呼び出し側が保持します
（ダッシュボードではブラウザ、`bot.py` ではJSONファイル、本番ではデータベース）。

## プロトタイプと本番版の違い

| | プロトタイプ | 本番版 |
|---|---|---|
| 実行 | ペーパー執行 | 専用コントラクトでアトミック実行（フラッシュローン対応） |
| 判定タイミング | 数秒ごと（公開RPC） | 新しいブロックごと（WebSocket・専用RPC／自前ノード） |
| 稼働環境 | Vercel（画面を開いている間だけスキャン） | 東京リージョンのVPSで24時間常駐 |
| 送信経路 | — | L2シーケンサー直接／Flashbots Protect |
| 記録 | ブラウザ・JSONファイル | データベース・日次レポート |

## 判定ロジックの要点

- 価格は「中値」ではなく、**実際のロットで見積もった実効価格**（手数料・価格インパクト込み）で比較します
- DEX⇄DEX は「Aで買う見積もり → その受取数量でBで売る見積もり」の2段階で、全プールを同じブロックで比較します
- 純利益 ＝ 価格差 − DEX手数料 − 価格インパクト − ガス代（L2実行ガス＋L1データ手数料）（CEX⇄DEX は CEX手数料・在庫移動コストも控除）
- 実行は、純利益が設定値以上・価格インパクトが上限以下・リスク上限内のときだけ
- Revert（取り消し）の損失は、保守的にガス代の全額で計上します
