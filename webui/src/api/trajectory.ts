import client from "./client";

export interface TrajectoryRecord {
  id: string;
  sessionID: string;
  messageID: string;
  turnID: string;
  turnNumber?: number | null;
  kind: string;
  title: string;
  text: string;
  status: string;
  archived: boolean;
  start: number | null;
  end: number | null;
  durationMs: number | null;
  input?: unknown;
  requestRef?: { messageID: string; partID: string } | null;
  output?: unknown;
  error?: unknown;
  tokens?: {
    input: number;
    output: number;
    reasoning: number;
    cache?: { read: number; write: number };
  };
  modelTiming?: { requestStart: number; firstOutput: number | null; lastOutput: number | null; finished: boolean } | null;
  cost?: number;
  raw: unknown;
}
export interface TrajectoryPage {
  sessionID: string;
  records: TrajectoryRecord[];
  hasOlder: boolean;
  before: string | null;
  hasNewer: boolean;
  messageCount: number;
}
export async function getTrajectory(
  sessionID: string,
  before?: string,
  signal?: AbortSignal,
): Promise<TrajectoryPage> {
  const response = await client.get(
    `/api/session/${encodeURIComponent(sessionID)}/trajectory`,
    { params: { before, limit: 50 }, signal },
  );
  return response.data;
}

export async function getTrajectoryRequest(sessionID: string, ref: NonNullable<TrajectoryRecord["requestRef"]>, signal?: AbortSignal): Promise<unknown> {
  const response = await client.get(
    `/api/session/${encodeURIComponent(sessionID)}/trajectory/${encodeURIComponent(ref.messageID)}/requests/${encodeURIComponent(ref.partID)}`,
    { signal },
  );
  return response.data;
}
