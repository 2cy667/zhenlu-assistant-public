import { request } from "./api";
import { sessionPath } from "./consultation";
import type { SessionDetail } from "./types";

export interface AnswerSource {
  id: string;
  kind: "segment" | "field";
  segment_id?: string;
  field_key?: string;
  label?: string;
  text?: string;
  value?: string;
  origin?: string;
}
export interface AssistantTurn {
  id: string;
  session_id: string;
  question: string;
  status: "answered" | "insufficient" | "out_of_scope";
  answers: { text: string; sources: AnswerSource[] }[];
  context_version: {
    transcript_id: string;
    transcript_revision: number;
    transcript_state: string;
    dialogue_id?: string | null;
    record_kind: "transcript" | "draft" | "confirmed";
    draft_revision: number | null;
    confirmed_version: number | null;
  };
  is_mock: boolean;
  notice: string;
  created_at: string;
}
export const listAnswers = (id: string, offset: number, signal?: AbortSignal) =>
  request<{ items: AssistantTurn[] }>(sessionPath(id) + `/assistant/questions?limit=50&offset=${offset}`, { signal });

export async function askQuestion(id: string, question: string, key: string, signal: AbortSignal) {
  const turn = await request<AssistantTurn>(sessionPath(id) + "/assistant/questions", {
    method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    body: JSON.stringify({ question }), signal,
  });
  if (turn.session_id !== id) throw new Error("回答与当前问诊不匹配，请刷新后重试。");
  return turn;
}

export function answerIsOlder(turn: AssistantTurn, session: SessionDetail) {
  const v = turn.context_version;
  return v.transcript_id !== session.transcript?.id ||
    v.transcript_revision !== session.transcript?.revision ||
    v.transcript_state !== session.transcript?.state ||
    (v.dialogue_id ?? null) !== (session.dialogue?.id ?? null) ||
    v.draft_revision !== (session.draft?.revision ?? null) ||
    v.confirmed_version !== (session.confirmed_version || null);
}
