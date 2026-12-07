import { Suspense } from "react";
import { ArchitectureView } from "./ArchitectureView";

async function View({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ArchitectureView id={Number(id)} />;
}

export default function ArchitecturePage({ params }: PageProps<"/repos/[id]/architecture">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading architecture…</p>}>
      <View params={params} />
    </Suspense>
  );
}
