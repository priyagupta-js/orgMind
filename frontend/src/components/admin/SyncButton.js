"use client";

import { useState } from "react";
import { CheckIcon, RefreshIcon } from "./icons";
import { syncRagIndex } from "@/services/documentService";

export default function SyncButton() {
  const [state, setState] = useState("idle"); // idle | syncing | done

  const [message, setMessage] = useState("");

  const handleSync = async () => {
    if (state === "syncing") return;
    setState("syncing");
    setMessage("");

    try {
      const res = await syncRagIndex();
      const synced = res.synced ?? 0;
      const upToDate = res.up_to_date ?? 0;
      const failed = res.failed ?? 0;
      const graphFailed = res.graph_failed ?? 0;
      const notRegistered = res.not_registered_in_r2 ?? 0;

      let summary = `Synced ${synced} doc${synced === 1 ? "" : "s"} (${upToDate} up to date)`;
      if (failed > 0) summary += `, ${failed} failed`;
      if (graphFailed > 0) summary += `, ${graphFailed} graph sync failed`;
      if (notRegistered > 0) summary += `, ${notRegistered} file${notRegistered === 1 ? "" : "s"} in storage not registered`;

      setMessage(summary);
      // Any failure is shown as an error, not as a green success.
      setState(failed > 0 || graphFailed > 0 ? "error" : "done");
      setTimeout(()=> setState("idle"), 5000);
    } catch (err) {
      setMessage(err.message || "Sync failed");
      setState("error");
      setTimeout(()=> setState("idle"), 5000);
    }
  };

  return (
    <div className="flex flex-col items-start gap-2 sm:items-end">
      <button
        type="button"
        onClick={handleSync}
        disabled={state === "syncing"}
        className="flex items-center gap-2 rounded-control bg-brand px-5 py-3 text-sm font-semibold text-on-brand shadow-card transition hover:bg-brand-hover focus:outline-none focus-visible:ring-4 focus-visible:ring-brand/25 disabled:opacity-70"
      >
        <RefreshIcon className={`h-4 w-4 ${state === "syncing" ? "animate-spin" : ""}`} />
        {state === "syncing" ? "Syncing..." : "Sync RAG Vector Index"}
      </button>

      <p aria-live="polite" className="h-4 text-xs">
        {state === "done" && (
          <span className="inline-flex items-center gap-1 text-success">
            <CheckIcon className="h-3.5 w-3.5" />
            { message || "Index synced just now"}
          </span>
        )}

        {state === "error" && (
          <span className="text-danger">
            {message}
          </span>
        )}
      </p>
    </div>
  );
}