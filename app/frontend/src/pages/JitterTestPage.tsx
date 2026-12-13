import { useState } from 'react';
import { Link } from 'react-router-dom';
import {
  buildGrafanaTraceUrl,
  executeJitter,
  JitterExecuteResult,
} from '../api/client';

export default function JitterTestPage() {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<JitterExecuteResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleRun() {
    setRunning(true);
    setError(null);
    try {
      const res = await executeJitter();
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : '実行エラー');
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="max-w-2xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold">ジッター遅延の実行・トレース確認</h1>
          <p className="text-sm text-slate-400 mt-1">
            APIを実行して意図的な遅延スパンを生成し、発行された Trace ID でGrafanaの波形を確認します。
          </p>
        </div>
        <Link
          to="/jitter-config"
          className="text-sm text-cyan-400 hover:underline"
        >
          ← 設定を変更
        </Link>
      </div>

      <div className="p-6 rounded-xl border border-slate-800 bg-slate-900/60 space-y-6">
        <button
          type="button"
          onClick={handleRun}
          disabled={running}
          className="w-full py-3.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-50 font-semibold text-white transition"
        >
          {running
            ? 'トレース通信を実行中（遅延シミュレーション中）...'
            : 'ジッター付きAPIリクエストを実行する'}
        </button>

        {error && (
          <div className="text-sm text-rose-400 bg-rose-950/50 border border-rose-800 rounded p-3">
            {error}
          </div>
        )}

        {result && (
          <div className="space-y-4 pt-2 border-t border-slate-800">
            <div className="grid grid-cols-3 gap-3 text-center">
              <div className="p-3 rounded-lg bg-slate-950 border border-slate-800">
                <div className="text-xs text-slate-400">実測応答時間</div>
                <div className="text-xl font-bold font-mono text-cyan-300 mt-1">
                  {result.actual_ms} ms
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-950 border border-slate-800">
                <div className="text-xs text-slate-400">BE スリープ</div>
                <div className="text-xl font-bold font-mono text-slate-200 mt-1">
                  {result.be_delay_ms} ms
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-950 border border-slate-800">
                <div className="text-xs text-slate-400">DB pg_sleep</div>
                <div className="text-xl font-bold font-mono text-amber-300 mt-1">
                  {result.db_delay_ms} ms
                </div>
              </div>
            </div>

            <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
              <div className="text-xs text-slate-400">発行された Trace ID</div>
              <div className="font-mono text-sm text-emerald-300 break-all">
                {result.trace_id || '(ローカル単体実行のためTrace ID未付与)'}
              </div>
            </div>

            <a
              href={buildGrafanaTraceUrl(result.trace_id)}
              className="block w-full text-center py-3 rounded-lg bg-emerald-600 hover:bg-emerald-500 font-semibold text-white transition"
            >
              この通信のトレース波形を Grafana で直接開く →
            </a>
          </div>
        )}
      </div>
    </div>
  );
}
