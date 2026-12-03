import { useState } from "react";

export default function CopyAuctionReference({ label, value }: { label: string; value: string }) {
  const [copiedValue, setCopiedValue] = useState<string>();
  const [copyFailed, setCopyFailed] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedValue(value);
      setCopyFailed(false);
    } catch {
      setCopyFailed(true);
    }
  }

  return (
    <span className="auction-portal-reference">
      <span>{label} <code>{value}</code></span>
      <button type="button" className="dashboard-source-button secondary" onClick={() => void copy()}
        aria-label={`Copy ${label} ${value}`}>
        {copiedValue === value ? "Copied" : "Copy"}
      </button>
      {copyFailed && <span role="status">Select the ID to copy it.</span>}
    </span>
  );
}
