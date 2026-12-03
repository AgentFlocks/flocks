import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getTrajectoryRequest, type TrajectoryRecord } from "@/api/trajectory";
import { extractErrorMessage } from "@/utils/error";
import TrajectoryRequest from "./TrajectoryRequest";

// Each snapshot has its own error/retry state; list polling never refetches it.
function useRequest(sessionID: string, record?: TrajectoryRecord, enabled = true) {
  const messageID = record?.requestRef?.messageID, partID = record?.requestRef?.partID;
  const [value, setValue] = useState<unknown>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    setValue(undefined);
    setError("");
    if (!enabled || !messageID || !partID) return;
    const controller = new AbortController();
    void getTrajectoryRequest(sessionID, { messageID, partID }, controller.signal)
      .then(result => { if (!controller.signal.aborted) setValue(result); })
      .catch(err => { if (!controller.signal.aborted) setError(extractErrorMessage(err)); });
    return () => controller.abort();
  }, [sessionID, messageID, partID, enabled, attempt]);
  return { value: value ?? record?.input, error, retry: () => setAttempt(n => n + 1) };
}

export default function TrajectoryRequestLoader({ sessionID, record, previous }: {
  sessionID: string; record: TrajectoryRecord; previous?: TrajectoryRecord;
}) {
  const { t } = useTranslation("common");
  const [compare, setCompare] = useState(false);
  const current = useRequest(sessionID, record);
  const prior = useRequest(sessionID, previous, compare);
  const error = current.error || prior.error;
  const retryFailed = () => {
    if (current.error) current.retry();
    if (prior.error) prior.retry();
  };
  return <>
    {error && <div role="alert" className="mb-3 text-xs text-red-600">{error} <button onClick={retryFailed}>{t("trajectory.refresh")}</button></div>}
    {!current.value && !error && <p role="status" className="mb-3 text-xs">{t("trajectory.loading")}</p>}
    {current.value != null && <TrajectoryRequest input={current.value} previous={prior.value} onCompare={() => setCompare(true)} />}
  </>;
}
