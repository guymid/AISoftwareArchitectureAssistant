import { Suspense } from "react";
import { RepoWorkspace } from "./RepoWorkspace";

async function Workspace({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <RepoWorkspace id={Number(id)} />;
}

export default function RepoPage({ params }: PageProps<"/repos/[id]">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading repository…</p>}>
      <Workspace params={params} />
    </Suspense>
  );
}
