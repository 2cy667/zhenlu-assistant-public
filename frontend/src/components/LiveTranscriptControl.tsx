import { useState } from "react";
import type { SessionDetail } from "../types";
import { Modal } from "./Modal";

export function LiveTranscriptControl({ workspace, fresh, error, busy, disabled, manualDirty, onStart, onFinish }: {
  workspace: SessionDetail; fresh: boolean; error: string; busy: boolean; disabled: boolean; manualDirty: boolean;
  onStart: () => Promise<boolean>; onFinish: () => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false), [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState("");
  const transcript = workspace.transcript;
  const streaming = transcript?.provider === "live-input" && transcript.state === "streaming";
  if (transcript && transcript.provider !== "live-input") return null;
  const label = !transcript ? "进入实时转写" : error || !fresh ? "连接待恢复" : streaming ? "正在接收" : "转写已结束";
  return <>
    <button className={`realtime-status-chip${error ? " needs-attention" : ""}`} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}><span className="realtime-chip-dot" aria-hidden="true" />{label}<span aria-hidden="true">⌄</span></button>
    {open && <Modal title={transcript ? "实时语音转写" : "进入实时语音转写"} onClose={() => setOpen(false)} closeDisabled={busy} footer={streaming ? <><button className="btn btn-secondary" disabled={busy} onClick={() => setOpen(false)}>继续接收</button><button className="btn btn-primary" disabled={busy || disabled || !fresh || !transcript?.segments.length} onClick={async () => { if (await onFinish()) setOpen(false); }}>{busy ? "正在结束…" : "结束转写"}</button></> : !transcript ? <button className="btn btn-primary" disabled={disabled || busy || manualDirty} onClick={async () => { if (await onStart()) setOpen(false); }}>{busy ? "正在开启…" : "开启接收"}</button> : undefined}>
      <p>{!transcript ? "开启后，接收采集端识别完成的问诊文字，转写和问诊提醒会随对话更新。" : streaming ? "采集端识别出的文字会自动显示。请先在采集端停止录音，等待最后一句到达后，再结束转写。" : "转写已结束，可打开病历草稿进行整理和审核。"}</p>
      {!transcript && manualDirty && <p role="status">手动录入的问诊内容尚未保存。请关闭此窗口返回录入区，保存文字，或点击“取消”放弃输入后再开启实时接收。</p>}
      {transcript && <><p>已接收 {transcript.segments.length} 句</p><div className="stream-session-link"><span>采集端关联会话</span><code>{workspace.id}</code><button className="btn btn-secondary btn-small" onClick={async () => { try { await navigator.clipboard.writeText(workspace.id); setCopied(true); setCopyError(""); } catch { setCopyError("复制未成功，请手动选择会话编号复制。"); } }}>{copied ? "已复制" : "复制会话编号"}</button></div></>}
      {streaming && !transcript.segments.length && <p className="small-note">尚未收到文字，收到问诊内容后才能结束并生成草稿。</p>}
      {(error || copyError) && <p className="field-error" role="alert">{error || copyError}</p>}
      <p className="small-note">此入口接收外部识别结果，不会启动电脑麦克风。</p>
    </Modal>}
  </>;
}
