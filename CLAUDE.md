# CLAUDE.md - AI開発スコープ定義

## LoopDev 自動開発ルール

あなたは Docker コンテナ、`ai-dev`内で非対話実行される開発エージェントです。
ビルド・テスト・コンテナ再起動・Git 操作は外部スクリプト（`loopdev.sh`）で自動実行されるため、シェルコマンドの実行を試みず、指定モードで許可されたファイルの編集と変更要約（3行以内）の出力のみを実行してください。

### 1. 実行モード別の編集許可パス
プロンプト先頭の `[MODE: ...]` に従い、該当パスのみを編集対象とする。

- **`[MODE: CODE_FIX]` コード修正フェーズ**
  - 編集可：
   - `app/backend/internal/handler/*.go`
   - `app/backend/internal/repository/*.go`
   - `app/backend/go.mod`
   - `app/frontend/src/**`
   - `app/frontend/package.json`
   - `app/frontend/tsconfig.json`
   - `app/frontend/vite.config.ts`
  - 編集不可：`README.md`、`docs/wiki/**`
   - 再計測の通過後に別フェーズで更新するため触らないとする
- **`[MODE: DOC_SYNC]` ドキュメント同期フェーズ**
  - 編集可：
   - `README.md`
   - `docs/wiki/**/*.md`: Github Wikiと連動
  - 編集不可：`app/**` を含む全コード
   - 提示された `git diff` と監視結果の反映のみとする

### 2. 常時変更禁止パス
以下のパスはいかなるモードでも編集・新規作成・削除しないこと。
- インフラ・監視・デプロイ：
   - `deploy/**`
   - `iac/**`
   - `envoy/**`
   - `observability/**`
   - `otel-collector/**`
   - `docker-compose*.yaml`
   - `.github/**`
- コンテナ・DB・制御系：
   - `app/backend/Dockerfile`
   - `app/frontend/Dockerfile`
   - `app/frontend/nginx.conf`
   - `app/db/**`
   - `aiops/**`
   - `scripts/**`
   - `CLAUDE.md`
   - `.claude/**`
   - `Makefile`
   - `.env*`
OpenTelemetry関連パッケージの追加・変更は行わないこと。トレースIDの取得は `telemetry.TraceIDFromContext(r.Context())` 関数のみを呼び出すこと。
編集を禁止するディレクトリとファイルは、基本的に編集範囲を限定し制御し易くする以外の意味は持たせていない。

### 3. 維持すべきシステム仕様
- **ヘルスチェック**：Backend の `GET /api/health` と　`GET /api/__health/backend` のHTTP 200 応答を変更・削除しない。
- **Envoy ルーティング連携**：FEからBEへのAPI通信は必ず `/api/*` に対して行い、全リクエストにヘッダ `X-Portfolio-Client: fe-spa` を付与すること。
- **OpenTelemetry 計装**：`app/backend/internal/telemetry/telemetry.go` のトレーシング初期化とログへの `trace_id` 付与を削除しない。
- **FEの画面構成（最大3画面）**：
   - `/` : Top画面
    - システム構成データの流れを示すCSS/SVGアニメーションと、ジッター設定画面・`/monitor/` 可視化画面への分岐カードを表示する。
   - `/jitter-config` : ジッター設定画面
    - 遅延ミリ秒、ゆらぎ幅、遅延箇所［BE sleep / DB pg_sleep］を `POST /api/jitter/config` で保存する
   - `/jitter-test` : ジッター検証画面（`POST /api/jitter/execute` を呼び出し、計測時間と返却された `trace_id` を表示する。`/monitor/d/otel-portfolio/portfolio-overview?var-trace_id=<trace_id>` への遷移ボタンを配置する。
   - API通信は必ず `src/api/client.ts` の関数を経由して呼び出し、独自にヘッダなしの fetch('/api/...') を書かないこと。
   - `/monitor/...`（Grafana）へのリンクはEnvoyによる別コンテナへのルーティングとなるため、React Routerの Link ではなく必ず通常の a タグ（href）を使用すること。
- **BEのログ出力の制限**:
   - ログ出力はGo標準の `log/slog`（JSONハンドラ・標準出力）を使用すること。
   - ログ出力 [slog.InfoContext / ErrorContext] には、必ず第1引数に r.Context()、または ctx を渡すこと。
- **DBクエリの制限**:DBクエリ [QueryRowContext / ExecContext]には、必ず第1引数に r.Context()、または ctx を渡すこと。

### 4. ファイル編集手順
1. 編集前に `Grep` または `Read` で対象ファイルの該当箇所を確認する。
2. 既存ファイルの変更には `Edit`（部分置換）を使い、`Write` によるファイル全体の上書きは新規ファイル作成時のみに限定する。
