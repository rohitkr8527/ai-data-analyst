export type Cell = string | number | boolean | null;

export interface Catalog {
  database: string;
  tables: Record<string, { columns: Record<string, string> }>;
}

export interface Evidence {
  id: string;
  title: string;
  objective: string | null;
  sql: string | null;
  code: string | null;
  calculation: string | null;
  columns: string[];
  rows: Cell[][];
  duration_ms: number;
  sources: string[];
}

export interface Analysis {
  status: 'complete' | 'partial' | 'clarification' | 'empty' | 'unsupported';
  answer: string;
  findings: { statement: string; evidence_id: string; evidence_ids?: string[] }[];
  steps: { agent: 'planner' | 'sql' | 'python' | 'reviewer'; detail: string; evidence_id: string | null }[];
  evidence: Evidence[];
  citations: string[];
  limitations: string[];
  sql_attempts: number;
  sandbox_runs?: number;
  model_calls?: number;
}

export interface Turn {
  question: string;
  result?: Analysis;
  error?: string;
}
