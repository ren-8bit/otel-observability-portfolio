# CLAUDE.md - AI開発スコープ定義

## 編集許可ディレクトリ
以下のディレクトリのファイル編集のみ許可をする。
- `app/frontend/` : React [Vite + TypeScript + Tailwind CSS] による3画面の実装
- `app/backend/internal/handler/` : Go標準 `net/http` ベースのAPIハンドラ実装
- `app/backend/internal/repository/` : PostgreSQLクエリ実装, 渡された `*sql.DB` をそのまま使用すること

## 編集禁止ディレクトリ
以下のインフラとOpenTelemetry基盤は編集を禁止とする。
- `docker-compose.yml`, `envoy/`, `otel-collector/`, `observability/`, `app/db/`
- `app/backend/cmd/`, `app/backend/internal/telemetry/`
なお、OpenTelemetry関連パッケージの追加・変更は行わないこと。トレースIDの取得は `telemetry.TraceIDFromContext(r.Context())` 関数のみを呼び出すこと。

## アプリケーション仕様
1. FEからBEへのAPI通信は必ず `/api/*` に対して行い、全リクエストにヘッダ `X-Portfolio-Client: fe-spa` を付与すること。
2. FEの画面構成（最大3画面）：
   - `/` : Top画面
    - システム構成データの流れを示すCSS/SVGアニメーションと、ジッター設定画面・`/monitor/` 可視化画面への分岐カードを表示する。
   - `/jitter-config` : ジッター設定画面
    - 遅延ミリ秒、ゆらぎ幅、遅延箇所［BE sleep / DB pg_sleep］を `POST /api/jitter/config` で保存する
   - `/jitter-test` : ジッター検証画面（`POST /api/jitter/execute` を呼び出し、計測時間と返却された `trace_id` を表示する。`/monitor/d/otel-portfolio/portfolio-overview?var-trace_id=<trace_id>` への遷移ボタンを配置する。
   - API通信は必ず `src/api/client.ts` の関数を経由して呼び出し、独自にヘッダなしの fetch('/api/...') を書かないこと。
   - `/monitor/...`（Grafana）へのリンクはEnvoyによる別コンテナへのルーティングとなるため、React Routerの Link ではなく必ず通常の a タグ（href）を使用すること。
3. BEのログ出力はGo標準の `log/slog`（JSONハンドラ・標準出力）を使用すること。
4. DBクエリ [QueryRowContext / ExecContext]、およびログ出力 [slog.InfoContext / ErrorContext] には、必ず第1引数に r.Context()、または ctx を渡すこと。
