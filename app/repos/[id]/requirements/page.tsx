import { Suspense } from "react";
import { RequirementsView } from "./RequirementsView";

async function View({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <RequirementsView id={Number(id)} />;
}

export default function RequirementsPage({ params }: PageProps<"/repos/[id]/requirements">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading requirements…</p>}>
      <View params={params} />
    </Suspense>
  );
}
