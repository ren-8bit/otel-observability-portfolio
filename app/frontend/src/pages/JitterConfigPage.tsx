import { FormEvent, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  DelayTarget,
  fetchJitterConfig,
  updateJitterConfig,
} from '../api/client';

export default function JitterConfigPage() {
  const navigate = useNavigate();
  const [baseDelayMs, setBaseDelayMs] = useState(200);
  const [jitterMs, setJitterMs] = useState(100);
  const [delayTarget, setDelayTarget] = useState<DelayTarget>('DB');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    fetchJitterConfig()
      .then((cfg) => {
        setBaseDelayMs(cfg.base_delay_ms);
        setJitterMs(cfg.jitter_ms);
        setDelayTarget(cfg.delay_target);
      })
      .catch((err: Error) => setMessage(err.message))
      .finally(() => setLoading(false));
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setMessage(null);
    try {
      await updateJitterConfig({
        base_delay_ms: baseDelayMs,
        jitter_ms: jitterMs,
        delay_target: delayTarget,
      });
      navigate('/jitter-test');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '保存エラー');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="max-w-2xl mx-auto space-y-6">
      <div>
        <h1 className="text-2xl font-bold">トレース遅延（ジッター）設定</h1>
        <p className="text-sm text-slate-400 mt-1">
          設定値はPostgreSQLに保存され、検証画面でのリクエスト実行時に反映されます。
        </p>
      </div>

      {loading ? (
        <div className="text-slate-400 text-sm">現在の設定を読み込み中...</div>
      ) : (
        <form
          onSubmit={handleSubmit}
          className="p-6 rounded-xl border border-slate-800 bg-slate-900/60 space-y-6"
        >
          <div className="space-y-2">
            <label className="flex justify-between text-sm font-medium">
              <span>ベース遅延時間 (base_delay_ms)</span>
              <span className="font-mono text-cyan-300">{baseDelayMs} ms</span>
            </label>
            <input
              type="range"
              min={0}
              max={3000}
              step={50}
              value={baseDelayMs}
              onChange={(e) => setBaseDelayMs(Number(e.target.value))}
              className="w-full accent-cyan-400"
            />
          </div>

          <div className="space-y-2">
            <label className="flex justify-between text-sm font-medium">
              <span>ランダムゆらぎ幅 (jitter_ms)</span>
              <span className="font-mono text-cyan-300">
                0 〜 +{jitterMs} ms
              </span>
            </label>
            <input
              type="range"
              min={0}
              max={2000}
              step={50}
              value={jitterMs}
              onChange={(e) => setJitterMs(Number(e.target.value))}
              className="w-full accent-cyan-400"
            />
          </div>

          <div className="space-y-2">
            <span className="block text-sm font-medium">
              遅延を発生させるレイヤー (delay_target)
            </span>
            <div className="grid grid-cols-3 gap-3">
              {(['BE', 'DB', 'BOTH'] as DelayTarget[]).map((target) => (
                <button
                  key={target}
                  type="button"
                  onClick={() => setDelayTarget(target)}
                  className={`py-2.5 px-3 rounded-lg border text-sm font-medium transition ${
                    delayTarget === target
                      ? 'border-cyan-400 bg-cyan-500/20 text-cyan-200'
                      : 'border-slate-700 bg-slate-950 text-slate-400 hover:text-white'
                  }`}
                >
                  {target === 'BE' && 'Go Backend'}
                  {target === 'DB' && 'PostgreSQL'}
                  {target === 'BOTH' && '両方 (50%ずつ)'}
                </button>
              ))}
            </div>
          </div>

          {message && (
            <div className="text-sm text-rose-400 bg-rose-950/50 border border-rose-800 rounded p-3">
              {message}
            </div>
          )}

          <button
            type="submit"
            disabled={saving}
            className="w-full py-3 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-50 font-semibold text-white transition"
          >
            {saving ? '保存中...' : '設定を保存してジッター検証画面へ進む →'}
          </button>
        </form>
      )}
    </div>
  );
}
