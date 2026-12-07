import { Suspense } from "react";
import { LabelView } from "./LabelView";

export default function LabelPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Label answers</h1>
        <p className="mt-1 max-w-3xl text-sm text-muted">
          Judge calibration: decide whether each answer is supported by the sources it cites. Judge only against the
          sources shown, not against what you know about the code. Some answers were altered on purpose; you are not told
          which. Your labels measure how far the local faithfulness judge can be trusted.
        </p>
      </div>
      <Suspense fallback={<p className="text-sm text-muted">Loading…</p>}>
        <LabelView />
      </Suspense>
    </div>
  );
}
