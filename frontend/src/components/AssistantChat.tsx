import { useEffect, useRef, useState } from "react";
import { ApiRequestError } from "../api";
import { answerIsOlder, askQuestion, listAnswers, type AssistantTurn } from "../assistant";
import type { SessionDetail } from "../types";
import { errorMessage } from "../utils";

interface Props {
  workspace: SessionDetail;
  disabled: boolean;
  draftDirty: boolean;
  onBusyChange: (busy: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
  onLocate: (ids: string[]) => void;
  onOpenDraft: (field?: string) => void;
}
const starters = ["概括本次问诊的主要症状", "当前记录中的过敏信息是什么？", "有哪些信息尚未明确？"];

export function AssistantChat({ workspace, disabled, draftDirty, onBusyChange, onDirtyChange, onLocate, onOpenDraft }: Props) {
  const [turns, setTurns] = useState<AssistantTurn[]>([]);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [loading, setLoading] = useState(true);
  const [historyError, setHistoryError] = useState("");
  const [error, setError] = useState("");
  const [more, setMore] = useState(false);
  const [reload, setReload] = useState(0);
  const [locallyLocked, setLocallyLocked] = useState(false);
  const offset = useRef(0), inFlight = useRef(false), mounted = useRef(true);
  const pendingRequest = useRef<{ question: string; key: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const list = useRef<HTMLDivElement>(null), input = useRef<HTMLTextAreaElement>(null);
  const follow = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; controller.current?.abort(); }; }, []);
  useEffect(() => {
    const lock = () => { setLocallyLocked(true); controller.current?.abort(); };
    const unlock = () => { setLocallyLocked(false); setReload(n => n + 1); };
    window.addEventListener("zhenlu:locked", lock);
    window.addEventListener("zhenlu:authenticated", unlock);
    return () => { window.removeEventListener("zhenlu:locked", lock); window.removeEventListener("zhenlu:authenticated", unlock); };
  }, []);
  useEffect(() => onDirtyChange(!!question.trim()), [question, onDirtyChange]);
  useEffect(() => {
    const abort = new AbortController();
    setLoading(true); setHistoryError("");
    listAnswers(workspace.id, 0, abort.signal).then(result => {
      if (abort.signal.aborted) return;
      if (result.items.some(t => t.session_id !== workspace.id)) throw new Error("问答记录与当前问诊不匹配。");
      setTurns(result.items.slice().reverse()); offset.current = result.items.length; setMore(result.items.length === 50);
    }).catch(e => { if (!abort.signal.aborted) setHistoryError(errorMessage(e)); })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [workspace.id, reload]);
  useEffect(() => { if (follow.current && list.current) list.current.scrollTop = list.current.scrollHeight; }, [turns, sending]);
  async function older() {
    if (loading) return;
    setLoading(true); setHistoryError("");
    const el = list.current, height = el?.scrollHeight ?? 0, top = el?.scrollTop ?? 0;
    try {
      const result = await listAnswers(workspace.id, offset.current);
      if (!mounted.current) return;
      if (result.items.some(t => t.session_id !== workspace.id)) throw new Error("问答记录与当前问诊不匹配。");
      follow.current = false;
      setTurns(current => [...result.items.slice().reverse().filter(t => !current.some(c => c.id === t.id)), ...current]);
      offset.current += result.items.length; setMore(result.items.length === 50);
      requestAnimationFrame(() => { if (el) el.scrollTop = top + el.scrollHeight - height; });
    } catch (e) { if (mounted.current) setHistoryError(errorMessage(e)); }
    finally { if (mounted.current) setLoading(false); }
  }
  async function send() {
    const text = question.trim();
    if (inFlight.current || locallyLocked || disabled || loading || historyError || !text || text.length > 2000 || !workspace.transcript?.segments.length) return;
    if (pendingRequest.current?.question !== text) pendingRequest.current = { question: text, key: crypto.randomUUID() };
    inFlight.current = true; setSending(true); onBusyChange(true); setError(""); follow.current = true;
    const abort = new AbortController(); controller.current = abort;
    const timeout = setTimeout(() => abort.abort(), 75000);
    try {
      const turn = await askQuestion(workspace.id, text, pendingRequest.current.key, abort.signal);
      if (!mounted.current) return;
      setTurns(current => current.some(t => t.id === turn.id) ? current : [...current, turn]);
      if (!turns.some(t => t.id === turn.id)) offset.current++;
      setQuestion(""); pendingRequest.current = null;
    } catch (e) {
      if (!mounted.current) return;
      // Keep the key after an ambiguous transport failure: retry retrieves the same job/answer.
      if (e instanceof ApiRequestError &&
          (e.jobStatus === "failed" || e.jobStatus === "interrupted" || e.code === "idempotency_conflict")) {
        pendingRequest.current = null;
      }
      setError(e instanceof DOMException && e.name === "AbortError"
        ? "等待回答超时，问题已保留。再次发送将核对原请求的处理结果。"
        : errorMessage(e));
    } finally {
      clearTimeout(timeout); inFlight.current = false;
      if (mounted.current) { setSending(false); onBusyChange(false); input.current?.focus(); }
    }
  }
  return <section className="card assistant-chat" aria-label="AI 问答">
    <header className="card-header"><div className="heading-row"><span className="assistant-monogram" aria-hidden="true">AI</span><div><h2>AI 问答</h2><p>围绕本次问诊，随时查询与整理</p></div></div><span className="badge badge-outline">当前会话</span></header>
    <div className="chat-messages" ref={list} onScroll={() => { const el = list.current; if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60; }}>
      {more && <button className="text-btn chat-history" disabled={loading || sending} onClick={() => void older()}>查看更早问答</button>}
      {loading && <p className="chat-status" role="status">正在读取问答记录…</p>}
      {historyError && <div className="chat-error" role="alert"><p>{historyError}</p><button className="text-btn" disabled={sending} onClick={() => setReload(n => n + 1)}>重新读取记录</button></div>}
      {!loading && !historyError && !turns.length && !sending && <div className="chat-welcome"><span className="chat-welcome-symbol" aria-hidden="true">AI</span><h3>把查找交给助手</h3><p>汇总症状、核对记录中的信息，<br />回答可展开查看原文依据。</p><div className="chat-starters">{starters.map(text => <button key={text} disabled={disabled} onClick={() => { setQuestion(text); input.current?.focus(); }}>{text}<span aria-hidden="true">↗</span></button>)}</div></div>}
      {turns.map(turn => <article className="chat-turn" key={turn.id}>
        <div className="chat-user"><span className="chat-speaker">医生</span><p>{turn.question}</p></div>
        <div className="chat-assistant"><span className="chat-speaker">诊录助手{turn.is_mock ? " · 模拟回答" : ""}</span><div className="chat-answer">
          {turn.status === "answered" ? turn.answers.map((answer, i) => <div className="chat-answer-part" key={i}><p>{answer.text}</p><details className="chat-citations"><summary>查看依据 · {answer.sources.length} 项</summary>{answer.sources.map(source => <div key={source.id}><small>{source.kind === "field" ? `${source.label || "病历字段"}${source.origin === "doctor" ? " · 医生修改" : ""}` : "问诊原文"}</small><p>{source.text || source.value}</p>{source.segment_id && workspace.transcript?.segments.some(s => s.id === source.segment_id) && <button className="text-btn" onClick={() => onLocate([source.segment_id!])}>定位原句</button>}{source.field_key && <button className="text-btn" onClick={() => onOpenDraft(source.field_key)}>查看病历字段</button>}</div>)}</details></div>) : <p>{turn.notice}</p>}
          <div className="chat-answer-meta">{turn.context_version.record_kind === "confirmed" ? `已确认病历 v${turn.context_version.confirmed_version}` : turn.context_version.record_kind === "draft" ? `病历草稿 v${turn.context_version.draft_revision}` : `问诊原文 v${turn.context_version.transcript_revision}`}{answerIsOlder(turn, workspace) && <span> · 基于较早记录</span>}</div>
        </div></div>
      </article>)}
      {sending && <div className="chat-turn"><div className="chat-user"><span className="chat-speaker">医生</span><p>{question}</p></div><p className="chat-status" role="status"><span className="spinner" aria-hidden="true" /> 正在查阅本次问诊记录…</p></div>}
    </div>
    <form className="chat-composer" onSubmit={e => { e.preventDefault(); void send(); }}>
      {error && <p className="field-error" role="alert">{error}</p>}
      {draftDirty && <p className="chat-note">病历有未保存修改，助手依据已保存版本回答。</p>}
      <label className="sr-only" htmlFor="assistant-question">向 AI 提问</label>
      <textarea id="assistant-question" ref={input} value={question} maxLength={2000} rows={3} disabled={sending || disabled || locallyLocked} onChange={e => setQuestion(e.target.value)} placeholder={workspace.transcript?.segments.length ? "输入问题，例如：患者提到了哪些用药？" : "等待问诊文字到达后，即可提问"} onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} />
      <div className="chat-compose-footer"><span>Enter 发送 · Shift + Enter 换行</span><button className="btn btn-primary btn-small" disabled={disabled || locallyLocked || sending || loading || !!historyError || !question.trim() || !workspace.transcript?.segments.length}>{sending ? "回答中…" : "发送 ↑"}</button></div>
      <p className="chat-scope">仅查询本次已保存记录，回答供医生核对。</p>
    </form>
  </section>;
}
