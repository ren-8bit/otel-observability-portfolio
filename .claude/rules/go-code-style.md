---
paths:
  - "app/backend/internal/handler/*.go"
  - "app/backend/internal/repository/*.go"
---

# Go Development Rules

## アーキテクチャ・依存関係
- 依存方向は `handler -> usecase -> repository` の一方向とし、逆方向の import は禁止
- `handler` 層には HTTP/gRPC のリクエスト解析・レスポンス変換のみを書き、ビジネスロジックを書かない
- インターフェースは「使う側（consumer）」のパッケージで定義し、実装側に巨大インターフェースを作らない

## エラーハンドリング
- エラーを握りつぶさない
  - 例： `_ = fn()` は `defer file.Close()` 等の明示的なクリーンアップ以外禁止
- エラーを上位に返す際は `fmt.Errorf("doing something: %w", err)` で文脈を付与してラップする
- エラー判定は `==` や文字列比較ではなく、必ず `errors.Is`、または `errors.As` を使う
- ライブラリコードやハンドラ内での `panic` は禁止
  - 但し、起動時の設定読み込み失敗のみ許容する

## Context・並行処理・リソース管理
- DBアクセス・外部API通信・I/O を行う関数は第1引数に `ctx context.Context` を受け取る
- `context.Background()`、または `context.TODO()` は `main` 関数とテスト以外で使わない
- `goroutine` を起動する場合は終了条件、`context` キャンセルや `errgroup` と `panic` リカバリを必ず設計する

## テスト
- テストはテーブル駆動テストを基本とし、`t.Run` でサブテスト化する
- テストの検証やモックはプロジェクト既存のライブラリに統一する
 - 例: `testify/assert` または標準 `testing` + `google/go-cmp`
- 変更後は `go test -race ./...` を実行してデータ競合がないことを確認する

## 禁止事項
- 暗黙的な副作用を避けるため、 `init()` 関数の新規追加は原則禁止
- パッケージ変数での状態保持のため、グローバルな可変変数は禁止

