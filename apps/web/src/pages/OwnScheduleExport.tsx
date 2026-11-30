import { useWriteIntent } from "../api/intent";
import { useEffect, useRef, useState } from "react";
import RetryJobButton from "../components/RetryJobButton";
import { api, type ExportJob } from "../api/client";

export default function OwnScheduleExport({
  versionId,
  teacherId,
  hasCourses,
}: {
  versionId: string;
  teacherId?: string | null;
  hasCourses: boolean;
}) {
  const [failedJob, setFailedJob] = useState<ExportJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const pending = useRef(false);
  const submit = useWriteIntent();
  const currentJob = useRef<ExportJob | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const download = async (format: "xlsx" | "pdf", resumed?: ExportJob) => {
    if (pending.current || !teacherId || !hasCourses) return;
    pending.current = true;
    setBusy(true);
    setMessage("正在生成本人课表…");
    try {
      setFailedJob(null);
      const payload = { version_id: versionId, format, scope: { type: "teacher", teacher_ids: [teacherId] } };
      const saved = currentJob.current;
      let job = resumed ?? (saved?.version_id === versionId && saved.format === format
        ? saved : await submit(payload, (key) => api.createExport(payload, key)));
      currentJob.current = job;
      for (
        let attempt = 0;
        attempt < 120 && !["completed", "failed"].includes(job.status);
        attempt++
      ) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        if (!alive.current) return;
        job = await api.exportJob(job.id);
        currentJob.current = job;
      }
      if (job.status !== "completed") {
        if (alive.current && job.status === "failed") setFailedJob(job);
        throw Error(job.error || "导出尚未完成，请稍后重试");
      }
      const blob = await api.downloadExport(job.id);
      if (!blob.size) throw Error("下载内容为空");
      currentJob.current = null;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `my-schedule.${format}`;
      anchor.click();
      URL.revokeObjectURL(url);
      if (alive.current) setMessage("本人课表已下载");
    } catch (reason) {
      if (alive.current)
        setMessage(
          reason instanceof Error ? reason.message : "下载失败，请重试",
        );
    } finally {
      pending.current = false;
      if (alive.current) setBusy(false);
    }
  };
  return (
    <div>
      <button
        disabled={busy || !teacherId || !hasCourses}
        onClick={() => void download("xlsx")}
      >
        下载我的Excel
      </button>
      <button
        disabled={busy || !teacherId || !hasCourses}
        onClick={() => void download("pdf")}
      >
        下载我的PDF
      </button>
      {failedJob?.retryable && <RetryJobButton kind="exports" id={failedJob.id} revision={failedJob.revision ?? 1} onRetried={async () => {
        const updated = await api.exportJob(failedJob.id);
        if (updated.status !== 'failed') await download(updated.format as 'xlsx' | 'pdf', updated);
        else setFailedJob(updated);
      }} />}
      <small role="status">
        {!teacherId
          ? "未绑定教师，无法下载本人课表"
          : !hasCourses
            ? "此版本没有本人课程"
            : message}
      </small>
    </div>
  );
}
