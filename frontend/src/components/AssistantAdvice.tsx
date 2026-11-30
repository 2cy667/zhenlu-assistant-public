import { useId, useState, type ReactNode } from "react";
import { visibleAdvice, type Advice, type LiveSnapshot, type TrackedItem } from "../consultation";
import { guidanceAnchor, validGuidance } from "../guidance";
import type { GuidanceItem, GuidanceStatus, SessionDetail } from "../types";
import { ConsultationGuidance } from "./ConsultationGuidance";

const categories: Record<string, string> = {
  follow_up: "建议追问",
  clarification: "待核实",
  red_flag: "重要线索",
  examination: "检查参考",
  treatment: "治疗方向",
  diagnostic_consideration: "鉴别思路",
};

const evidenceKinds = {
  clue: "触发线索",
  counterpoint: "反向或限制信息",
  context: "相关背景",
};

interface Props {
  workspace: SessionDetail;
  live: LiveSnapshot | null;
  fresh: boolean;
  error: string;
  itemBusy: boolean;
  onItemAction: (item: TrackedItem, status: GuidanceStatus) => void;
  onUpdate: (next: SessionDetail) => void;
  onLocate: (ids: string[]) => void;
}

function AdviceCard({ advice, versionLabel, locatable, onLocate, children }: {
  advice: Advice;
  versionLabel: string;
  locatable: Set<string>;
  onLocate: Props["onLocate"];
  children?: ReactNode;
}) {
  const sourceIds = advice.sources.map(source => source.id).filter(id => locatable.has(id));
  const evidence = advice.evidence ?? [];
  const category = categories[advice.category] ?? "会诊建议";
  const tone = advice.category === "follow_up" ? "follow_up" : "verify";

  return (
    <article className={`sentence-hint hint-${tone}`}>
      <span className="chat-advice-category">{category}{versionLabel && ` · ${versionLabel}`}</span>
      <h4>{advice.title}</h4>
      <p>{advice.suggestion}</p>
      {advice.limitations && <p><strong>判断局限</strong> {advice.limitations}</p>}
      {advice.missing_information.length > 0 && <p><strong>待补信息</strong> {advice.missing_information.join("、")}</p>}
      <details className="chat-citations">
        <summary>查看理由与依据</summary>
        <p>{advice.rationale}</p>
        {advice.sources.map(source => (
          <div key={source.id}>
            <small>问诊原文</small>
            <p>{source.text}</p>
            {evidence.filter(ref => ref.segment_id === source.id).map(ref => (
              <p key={JSON.stringify([ref.kind, ref.quote])}><strong>{evidenceKinds[ref.kind]}</strong>「{ref.quote}」</p>
            ))}
            {locatable.has(source.id) && <button type="button" className="text-btn" onClick={() => onLocate([source.id])}>定位原句</button>}
          </div>
        ))}
        {advice.history_sources.map(field => (
          <div key={`${field.session_id}:${field.field_key}`}>
            <small>上次确认病历 · {field.confirmed_at.slice(0, 10)} · 第 {field.version} 版</small>
            <p>{field.label}　{field.value}</p>
          </div>
        ))}
      </details>
      <div className="sentence-hint-actions">
        {sourceIds.length > 0 && (
          <button type="button" onClick={() => onLocate(sourceIds)}>核对 {sourceIds.length} 句原文</button>
        )}
        {children}
      </div>
    </article>
  );
}

export function AssistantAdvice({ workspace, live, fresh, error, itemBusy, onItemAction, onUpdate, onLocate }: Props) {
  const [expanded, setExpanded] = useState(true);
  const listId = useId();
  const segments = workspace.transcript?.segments ?? [];
  const realtime = workspace.realtime;
  const guidance = validGuidance(realtime?.guidance) ? realtime.guidance : null;
  const linked: GuidanceItem[] = [];
  let activeCount = 0;
  let unlinked = 0;
  for (const item of guidance?.items ?? []) {
    const anchor = guidanceAnchor(item, segments);
    if (anchor) linked.push(item);
    if (item.status === "open" || item.status === "asked") {
      activeCount++;
      if (!anchor) unlinked++;
    }
  }
  const assistant = live?.assistant;
  const advice = visibleAdvice(live, workspace);
  const cards = realtime ? [] : (advice?.run.suggestions ?? []);
  const versionLabel = !advice?.current ? "较早转录" : !fresh ? "待同步" : "";

  let status = "等待问诊内容";
  if (realtime) {
    if (!guidance) status = realtime.guidance ? "提醒暂不可用" : "提醒未启用";
    else if (!fresh) status = "正在同步";
    else if (guidance.status === "failed") status = "更新失败，保留上次结果";
    else if (guidance.status !== "ready" || guidance.transcript_revision !== realtime.transcript_revision) status = "正在分析新对话";
    else if (unlinked) status = `${unlinked} 条提醒等待关联原句`;
    else status = activeCount ? `${activeCount} 条待处理` : "暂无待处理提醒";
  } else if (error) status = error;
  else if (!fresh) status = "正在同步";
  else if (workspace.confirmed_version) status = "病历已确认";
  else if (!assistant?.available || !assistant.enabled) status = "未启用";
  else if (assistant.error) status = assistant.error.message;
  else if (!assistant.worker_enabled) status = "后台分析未启用";
  else if (advice && !advice.current) status = "基于较早转录，等待最新分析";
  else if (assistant.pending || assistant.active_run_id) status = "正在分析新对话";
  else if (advice) status = cards.length ? `${cards.length} 条建议` : "本轮无新增建议";
  const hasItems = cards.length > 0 || linked.length > 0;
  const locatable = new Set(segments.map(segment => segment.id));

  return (
    <section className="chat-advice" aria-label="实时会诊建议">
      <div className="chat-advice-header">
        <h3>实时会诊建议</h3>
        <span role="status">{status}</span>
        {hasItems && (
          <button type="button" className="text-btn" aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded(value => !value)}>
            {expanded ? "收起建议" : "展开建议"}
          </button>
        )}
      </div>
      {hasItems && (
        <div id={listId} className="chat-advice-list" hidden={!expanded}>
          {linked.map(item => (
            <ConsultationGuidance key={item.id} workspace={workspace} item={item} fresh={fresh && !itemBusy} onUpdate={onUpdate} onLocate={onLocate} />
          ))}
          {cards.map(card => {
            const item = live?.items.find(candidate => candidate.id === card.item_id);
            const canAct = advice?.current && item && !workspace.confirmed_version;
            return (
              <AdviceCard key={card.id} advice={card} versionLabel={versionLabel} locatable={locatable} onLocate={onLocate}>
                {canAct && <>
                  <button type="button" disabled={!fresh || itemBusy} onClick={() => onItemAction(item, "asked")}>标记已问</button>
                  <button type="button" disabled={!fresh || itemBusy} onClick={() => onItemAction(item, "resolved")}>已核实</button>
                  <button type="button" disabled={!fresh || itemBusy} onClick={() => onItemAction(item, "dismissed")}>略过</button>
                </>}
              </AdviceCard>
            );
          })}
        </div>
      )}
    </section>
  );
}
