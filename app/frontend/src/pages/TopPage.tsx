import { Link } from 'react-router-dom';
import { GRAFANA_DASHBOARD_URL } from '../api/client';

const NODES = [
  { name: 'Envoy Proxy', sub: 'Routing / Trace起点' },
  { name: 'FE / Go API', sub: 'SPA + OTel SDK' },
  { name: 'PostgreSQL', sub: 'pg_sleep 遅延再現' },
  { name: 'OTel Collector', sub: 'IPマスク / 負荷収集' },
  { name: 'Grafana', sub: 'Tempo / Loki / Prom' },
];

export default function TopPage() {
  return (
    <div className="space-y-8">
      <section className="space-y-3">
        <span className="inline-block text-xs font-mono uppercase tracking-wider px-2.5 py-1 rounded bg-cyan-500/10 text-cyan-300 border border-cyan-500/30">
          Infrastructure Portfolio
        </span>
        <h1 className="text-3xl font-bold tracking-tight">
          OpenTelemetry 稼働データ可視化デモ
        </h1>
        <p className="text-slate-400 leading-relaxed">
          Envoy・3層Webアプリ（React / Go / PostgreSQL）・OpenTelemetry Collector
          を連携させ、意図的に発生させたジッター（通信遅延）のトレース波形、IPマスク済み稼働ログ、コンテナ負荷を一元可視化するデモ環境です。
        </p>
      </section>

      {/* パケットの流れを示すアニメーションパイプライン */}
      <section className="p-6 rounded-xl border border-slate-800 bg-slate-900/60 space-y-4">
        <div className="text-xs font-mono text-slate-400">
          LIVE TELEMETRY PIPELINE ARCHITECTURE
        </div>
        <div className="relative overflow-hidden py-2">
          <div className="h-1 bg-slate-800 rounded-full overflow-hidden mb-4">
            <div className="w-1/3 h-full bg-gradient-to-r from-cyan-500 to-emerald-400 animate-packet" />
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
            {NODES.map((node) => (
              <div
                key={node.name}
                className="p-3 rounded-lg border border-slate-800 bg-slate-950/80 text-center"
              >
                <div className="text-sm font-semibold text-slate-200">
                  {node.name}
                </div>
                <div className="text-xs text-slate-400 mt-1">{node.sub}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* メイン分岐案内カード */}
      <section className="grid md:grid-cols-2 gap-6">
        <Link
          to="/jitter-config"
          className="group p-6 rounded-xl border border-cyan-500/30 bg-slate-900/70 hover:bg-slate-900 hover:border-cyan-400 transition block"
        >
          <div className="text-xs font-mono text-cyan-400 mb-2">
            STEP 01 / SIMULATE LATENCY
          </div>
          <h2 className="text-xl font-bold group-hover:text-cyan-300 transition">
            ジッター（遅延）管理・検証へ進む →
          </h2>
          <p className="text-sm text-slate-400 mt-2 leading-relaxed">
            バックエンド処理またはPostgreSQLクエリに任意の遅延・ゆらぎ幅を設定し、実際にトレースIDを発行して応答時間を計測します。
          </p>
        </Link>

        <a
          href={GRAFANA_DASHBOARD_URL}
          className="group p-6 rounded-xl border border-emerald-500/30 bg-slate-900/70 hover:bg-slate-900 hover:border-emerald-400 transition block"
        >
          <div className="text-xs font-mono text-emerald-400 mb-2">
            STEP 02 / OBSERVE TELEMETRY
          </div>
          <h2 className="text-xl font-bold group-hover:text-emerald-300 transition">
            稼働データ可視化画面（Grafana）を開く →
          </h2>
          <p className="text-sm text-slate-400 mt-2 leading-relaxed">
            分散トレースのウォーターフォール波形、IPアドレスを自動マスクした全4層コンテナログ、CPU・メモリ負荷をリアルタイムに確認します。
          </p>
        </a>
      </section>
    </div>
  );
}
