import { useEffect, useRef, useState } from "react";
import { request } from "../api";
import {
  linkPatient,
  sessionPath,
  write,
  type FollowUpSummary,
  type LiveSnapshot,
  type Patient,
  type TrackedItem,
} from "../consultation";
import type { GuidanceStatus, SessionDetail } from "../types";
import { errorMessage, formatShortDateTime } from "../utils";
import { PatientPicker } from "./PatientPicker";
import { SpeakerChip } from "./SpeakerChip";

const labels: Record<GuidanceStatus, string> = {
  open: "待核实",
  asked: "已问待答",
  resolved: "已解决",
  dismissed: "已忽略",
};
export function FollowUpPanel({
  session,
  actor,
  live,
  fresh,
  disabled,
  refresh,
  onUpdate,
  onAction,
  onOpenSession,
  onDirtyChange,
}: {
  session: SessionDetail;
  actor: string;
  live: LiveSnapshot | null;
  fresh: boolean;
  disabled: boolean;
  refresh: () => void;
  onUpdate: (s: SessionDetail) => void;
  onOpenSession: (id: string) => void;
  onDirtyChange: (dirty: boolean) => void;
  onAction: (
    i: TrackedItem,
    status: GuidanceStatus,
    result?: string,
    carry?: boolean,
  ) => Promise<boolean>;
}) {
  const path = sessionPath(session.id);
  const [summary, setSummary] = useState<FollowUpSummary | null>(null);
  const [retry, setRetry] = useState(0),
    [loadError, setLoadError] = useState("");
  const [patient, setPatient] = useState<Patient | null>(null);
  const [title, setTitle] = useState(""),
    [carry, setCarry] = useState(false);
  const [editing, setEditing] = useState<TrackedItem | null>(null),
    [result, setResult] = useState(""),
    [carryEdit, setCarryEdit] = useState(false);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const requestId = useRef(crypto.randomUUID());
  const readOnly = !!session.confirmed_version;
  useEffect(() => {
    const c = new AbortController();
    setLoadError("");
    request<FollowUpSummary>(path + "/follow-up-summary", { signal: c.signal })
      .then((v) => {
        if (!c.signal.aborted) setSummary(v);
      })
      .catch((e) => {
        if (!c.signal.aborted) setLoadError(errorMessage(e));
      });
    return () => c.abort();
  }, [
    path,
    session.patient_id,
    session.draft?.revision,
    session.confirmed_version,
    retry,
  ]);
  async function run(task: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  const previous = summary?.previous_record;
  const review = summary?.prior_visit_for_review;
  const items = live?.items ?? summary?.pending_items;
  const locked = disabled || busy;
  const unsaved = Boolean(
    title.trim() ||
    (editing &&
      (result !== editing.result || carryEdit !== editing.carry_forward)),
  );
  useEffect(() => onDirtyChange(unsaved), [unsaved, onDirtyChange]);
  return (
    <section className="card follow-up-panel">
      <details open={Boolean(previous || review)}>
        <summary>
          复诊回顾与随访事项
          {items?.length ? `（${items.length}）` : ""}
        </summary>
        {loadError && (
          <p role="alert">
            {loadError}{" "}
            <button className="text-btn" onClick={() => setRetry((n) => n + 1)}>
              重试
            </button>
          </p>
        )}
        {!session.patient_id ? (
          <div>
            <p>此问诊尚未关联患者档案。</p>
            {(!session.transcript || readOnly) && (
              <>
                <PatientPicker selected={patient} onSelect={setPatient} />
                <button
                  className="btn btn-secondary"
                  disabled={!patient || locked}
                  onClick={() =>
                    void run(async () => {
                      onUpdate(await linkPatient(session.id, patient!.id));
                      refresh();
                    })
                  }
                >
                  确认关联此患者
                </button>
              </>
            )}
          </div>
        ) : previous ? (
          <>
            <h3>上次确认病历</h3>
            <p>
              {previous.confirmed_at.slice(0, 10)} · 第 {previous.version} 版
            </p>
            {previous.fields.map((f) => {
              const pair = summary?.comparisons.find(
                (c) => c.field_key === f.key,
              );
              return (
                <details key={f.key}>
                  <summary>
                    {f.label} · {f.value}
                  </summary>
                  <p>本次记录：{pair?.current_value ?? "待生成草稿"}</p>
                  {f.sources.map((s) => (
                    <p key={s.id}>
                      上次原话 · <SpeakerChip speaker={s.speaker} /> {s.text}
                    </p>
                  ))}
                  {pair?.current_sources.map((s) => (
                    <p key={s.id}>
                      本次原话 · <SpeakerChip speaker={s.speaker} /> {s.text}
                    </p>
                  ))}
                </details>
              );
            })}
          </>
        ) : (
          summary && !review && <p>本次问诊开始时，该档案还没有已确认的病历。</p>
        )}
        {review && (
          <section>
            <h3>{review.confirmed_at ? "上次病历 · 本次开始后确认" : "上次病历草稿 · 待医生确认"}</h3>
            <p>{formatShortDateTime(review.visit_started_at)} 就诊。以下内容供回顾，本次助手仅引用问诊开始时已确认的记录。</p>
            <dl>
              {review.fields.map((field) => (
                <div key={field.key}><dt>{field.label}</dt><dd>{field.value}</dd></div>
              ))}
            </dl>
            {review.follow_up_titles.length > 0 && (
              <>
                <h4>上次留下的随访事项</h4>
                <ul>{review.follow_up_titles.map((title, index) => <li key={index}>{title}</li>)}</ul>
              </>
            )}
            <button type="button" className="btn btn-secondary btn-small"
              onClick={() => onOpenSession(review.session_id)}>
              {review.confirmed_at ? "查看上次问诊" : "前往上次问诊审核草稿"}
            </button>
          </section>
        )}
        <h3>会诊事项</h3>
        {items && !items.length && <p>暂无事项。</p>}
        {items?.map((i) => (
          <div className="follow-up-item" key={i.id}>
            <strong>{i.title}</strong> · {labels[i.status]}{" "}
            {i.origin_session_id !== session.id ? "· 上次随访" : ""}{" "}
            {i.carry_forward ? "· 下次随访" : ""}
            {i.result && <p>{i.result}</p>}
            {!readOnly && (
              <button
                className="text-btn"
                disabled={locked || !fresh}
                onClick={() => {
                  setEditing(i);
                  setResult(i.result);
                  setCarryEdit(i.carry_forward);
                }}
              >
                处理事项
              </button>
            )}
            {editing?.id === i.id && !readOnly && (
              <div>
                {editing.revision !== i.revision && (
                  <p role="status">
                    事项已更新，请核对最新状态。
                    <button className="text-btn" onClick={() => setEditing(i)}>
                      按最新版本继续编辑
                    </button>
                  </p>
                )}
                <label className="form-label">
                  核实结果
                  <input
                    maxLength={1000}
                    value={result}
                    onChange={(e) => setResult(e.target.value)}
                  />
                </label>
                {session.patient_id && (
                  <label>
                    <input
                      type="checkbox"
                      checked={carryEdit}
                      onChange={(e) => setCarryEdit(e.target.checked)}
                    />{" "}
                    下次随访
                  </label>
                )}
                <div className="page-actions">
                  {(Object.keys(labels) as GuidanceStatus[]).map((status) => (
                    <button
                      key={status}
                      className="btn btn-small"
                      disabled={
                        locked || !fresh || editing.revision !== i.revision
                      }
                      onClick={() =>
                        void run(async () => {
                          if (
                            await onAction(editing, status, result, carryEdit)
                          )
                            setEditing(null);
                        })
                      }
                    >
                      {labels[status]}
                    </button>
                  ))}
                </div>
                <button className="text-btn" onClick={() => setEditing(null)}>
                  取消
                </button>
              </div>
            )}
          </div>
        ))}
        {!readOnly && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                await write(path + "/items", "POST", {
                  request_id: requestId.current,
                  title: title.trim(),
                  actor,
                  carry_forward: carry,
                });
                setTitle("");
                setCarry(false);
                requestId.current = crypto.randomUUID();
                refresh();
              });
            }}
          >
            <label className="form-label">
              新增事项
              <input
                value={title}
                disabled={busy}
                required
                maxLength={160}
                onChange={(e) => {
                  setTitle(e.target.value);
                  requestId.current = crypto.randomUUID();
                }}
              />
            </label>
            {session.patient_id && (
              <label>
                <input
                  type="checkbox"
                  checked={carry}
                  disabled={busy}
                  onChange={(e) => {
                    setCarry(e.target.checked);
                    requestId.current = crypto.randomUUID();
                  }}
                />{" "}
                下次随访
              </label>
            )}
            <button
              className="btn btn-secondary btn-small"
              disabled={locked || !title.trim()}
            >
              保存事项
            </button>
          </form>
        )}
      </details>
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
