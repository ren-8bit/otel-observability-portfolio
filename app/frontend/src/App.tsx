import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { GRAFANA_DASHBOARD_URL } from './api/client';
import TopPage from './pages/TopPage';
import JitterConfigPage from './pages/JitterConfigPage';
import JitterTestPage from './pages/JitterTestPage';

export default function App() {
  const location = useLocation();

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/80 backdrop-blur">
        <div className="max-w-5xl mx-auto px-4 h-14 flex items-center justify-between">
          <Link to="/" className="font-bold tracking-tight text-cyan-400">
            OTel Observability Demo
          </Link>
          <nav className="flex items-center gap-4 text-sm">
            <Link
              to="/"
              className={
                location.pathname === '/'
                  ? 'text-white font-semibold'
                  : 'text-slate-400 hover:text-white'
              }
            >
              1. Top
            </Link>
            <Link
              to="/jitter-config"
              className={
                location.pathname === '/jitter-config'
                  ? 'text-white font-semibold'
                  : 'text-slate-400 hover:text-white'
              }
            >
              2. ジッター設定
            </Link>
            <Link
              to="/jitter-test"
              className={
                location.pathname === '/jitter-test'
                  ? 'text-white font-semibold'
                  : 'text-slate-400 hover:text-white'
              }
            >
              3. ジッター検証
            </Link>
            {/* /monitor/ はEnvoyで別コンテナ(Grafana)へ振り分けるため必ず通常の <a> タグを使うこと */}
            <a
              href={GRAFANA_DASHBOARD_URL}
              className="px-3 py-1.5 rounded bg-emerald-600/20 border border-emerald-500/40 text-emerald-300 hover:bg-emerald-600/30 transition"
            >
              Grafana 可視化画面 →
            </a>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-5xl w-full mx-auto px-4 py-8">
        <Routes>
          <Route path="/" element={<TopPage />} />
          <Route path="/jitter-config" element={<JitterConfigPage />} />
          <Route path="/jitter-test" element={<JitterTestPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </div>
  );
}
