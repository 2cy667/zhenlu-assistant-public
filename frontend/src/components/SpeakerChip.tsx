import type { DialogueTurn } from "../types";

export function SpeakerChip({ speaker, turn }: { speaker?: string; turn?: DialogueTurn }) {
  const role = turn?.role ?? speaker;
  let label = "待确认";
  if (turn?.content_kind === "annotation") label = "原文标注";
  else if (role === "医生" || role === "医师") label = "医生";
  else if (role === "患者" || role === "病人") label = "患者";
  const tone = label === "医生" ? "doctor" : label === "患者" ? "patient" : "unknown";
  return <span className={`speaker-chip ${tone}`}>{label}</span>;
}
