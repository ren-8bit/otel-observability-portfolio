export type DelayTarget = 'BE' | 'DB' | 'BOTH';

export interface JitterConfig {
  base_delay_ms: number;
  jitter_ms: number;
  delay_target: DelayTarget;
  updated_at?: string;
}

export interface JitterExecuteResult {
  trace_id: string;
  delay_target: DelayTarget;
  be_delay_ms: number;
  db_delay_ms: number;
  actual_ms: number;
  executed_at: string;
}

// /api/* 保護ルールの付与
const DEFAULT_HEADERS: HeadersInit = {
  'Content-Type': 'application/json',
  'X-Portfolio-Client': 'fe-spa',
};

export async function fetchJitterConfig(): Promise<JitterConfig> {
  const res = await fetch('/api/jitter/config', {
    method: 'GET',
    headers: DEFAULT_HEADERS,
  });
  if (!res.ok) {
    throw new Error(`設定の取得に失敗しました (status: ${res.status})`);
  }
  return res.json();
}

export async function updateJitterConfig(
  config: Omit<JitterConfig, 'updated_at'>
): Promise<JitterConfig> {
  const res = await fetch('/api/jitter/config', {
    method: 'POST',
    headers: DEFAULT_HEADERS,
    body: JSON.stringify(config),
  });
  if (!res.ok) {
    throw new Error(`設定の保存に失敗しました (status: ${res.status})`);
  }
  return res.json();
}

export async function executeJitter(): Promise<JitterExecuteResult> {
  const res = await fetch('/api/jitter/execute', {
    method: 'POST',
    headers: DEFAULT_HEADERS,
  });
  if (!res.ok) {
    throw new Error(`ジッター実行に失敗しました (status: ${res.status})`);
  }
  return res.json();
}

// Grafanaダッシュボード、および特定トレース波形の直リンクURLを生成
export const GRAFANA_DASHBOARD_URL =
  '/monitor/d/otel-portfolio/portfolio-overview';

export function buildGrafanaTraceUrl(traceId: string): string {
  if (!traceId) return GRAFANA_DASHBOARD_URL;
  return `${GRAFANA_DASHBOARD_URL}?var-trace_id=${encodeURIComponent(traceId)}`;
}
