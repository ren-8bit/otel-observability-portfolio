# otel-observability-portfolio


## tree 

```
otel-observability-portfolio/
├── CLAUDE.md                   # Claude Code + Ollama 制御ルール
├── docker-compose.yml          # リソース上限・2系統ネットワーク・4層ログ定義
├── envoy/
│   └── envoy.yaml              # パス振り分け・Grafana管理遮断・OTelトレース起点
├── otel-collector/
│   └── config.yaml             # 4層ログ収集・IPマスク加工・docker_stats負荷収集
├── observability/
│   ├── prometheus.yml
│   ├── loki-config.yaml
│   ├── tempo-config.yaml
│   └── grafana/provisioning/   # データソースと閲覧専用ダッシュボードの自動投入
└── app/
    ├── db/init.sql
    ├── frontend/               # [Claude Code担当] Vite + React + multi-stage Nginx
    └── backend/                # [Claude Code担当] telemetryのみ固定 / handler以下のみ
```
