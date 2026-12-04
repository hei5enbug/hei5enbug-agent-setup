export type RiskMark = { level: "critical" | "always" | "write"; label: string; impact: string | null };
export type BoardAgentTimes = { startedAt: number | null; endedAt: number | null; model?: string | null };
export type BoardCache = { read: number; creation: number; input: number };
export type BoardLimit = { kind: string; percentUsed: number; resetsAt: string | null };
export type BoardUsage = { contextPercent: number | null; rateLimits: BoardLimit[] };
export type BoardCodex = { at: number | null; percent: number | null };
export type BoardMode = "collapsed" | "expanded" | "hidden";
export type BoardFileJob = {
  id: string;
  kind: "codex_run" | "e2e_campaign";
  role: string;
  model: string;
  effort: string;
  purpose: string;
  assignment: string;
  callerToolUseId: string | null;
  retryCount: number;
  mtime: number;
  pid: number | null;
  startedAt: number | null;
  endedAt: number | null;
  state: "running" | "queued" | "done" | "failed" | "ended";
  lastLine: string;
  progress: { done: number; total: number } | null;
  exit: number | null;
  error: string | null;
};
export type BoardShellJob = { purpose: string; startedAt: number; endedAt: number | null; isError: boolean; isBackground: boolean };
export type BoardDismissed = { session: string | null; ids: string[] };

declare module "claude-code" {
  interface PluginState {
    "hei5enbug-agent-setup": {
      riskMarks: StateFamily<RiskMark | null>;
      boardEdits: Record<string, string[]>;
      boardAgents: Record<string, BoardAgentTimes>;
      boardAnnounced: string[];
      boardCache: BoardCache;
      boardUsage: BoardUsage | null;
      boardCodex: BoardCodex;
      boardTick: number;
      boardMainActive: boolean;
      boardUsageStale: boolean;
      boardMode: BoardMode;
      boardFiles: BoardFileJob[];
      boardShell: Record<string, BoardShellJob>;
      boardDismissed: BoardDismissed;
      roleMarkerSession: string | null;
      redactIds: Record<string, string>;
    };
  }
}
