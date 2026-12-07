import { Suspense } from "react";
import { EvalsView } from "./EvalsView";

export default function EvalsPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Evaluation</h1>
        <p className="mt-1 text-sm text-muted">
          Every stored evaluation run (backend/evals/results), the CI regression gate and judge calibration. All datasets
          were written by Claude and are not yet human-reviewed: read these as development measurements.
        </p>
      </div>
      <Suspense fallback={<p className="text-sm text-muted">Loading…</p>}>
        <EvalsView />
      </Suspense>
    </div>
  );
}
