import { Suspense } from "react";
import { ReviewsView } from "./ReviewsView";

async function View({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ReviewsView id={Number(id)} />;
}

export default function ReviewsPage({ params }: PageProps<"/repos/[id]/reviews">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading reviews…</p>}>
      <View params={params} />
    </Suspense>
  );
}
