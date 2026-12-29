---
paths:
  - "app/frontend/src/**/*.{ts,tsx}"
  - "app/frontend/vite.config.ts"
---

# React / Frontend Rules

## コンポーネント設計
- 1ファイルにつき1コンポーネントを原則とし、Props の型は同ファイル内に `type Props = { ... }` で定義する
- `React.FC` は使わず、通常の関数宣言で書く
  - 例： `export function ComponentName({ ... }: Props)`
- 共通UI部品は `src/components/ui/` に置き、ドメインロジックやAPI通信を含めない

## 状態管理・データ取得
- データは `useEffect` で fetch せず、TanStack Query、または Server Components を使う
- `useEffect` は外部システムとの同期のみに使い、props や state からの派生値の計算には使わない
- フォームは React Hook Form + Zod でバリデーションを統一する

## スタイリング・UI
- スタイルは Tailwind CSS のユーティリティクラスを使い、インライン `style` 属性は動的な数値以外は禁止とする
- アイコンは `lucide-react` からインポートする
- ユーザーに表示する文言・エラーメッセージは日本語で記述する

## 禁止事項
- 早期最適化としての `useMemo` / `useCallback` は書かない
  - 計測が必要な場合や参照同一性が必須な場合のみ
- `any` 型および `@ts-ignore` の使用は禁止
