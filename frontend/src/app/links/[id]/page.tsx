import { Suspense } from "react";
import { LinkDetailView } from "@/components/LinkDetailView";
import { PageLoading } from "@/components/ui";

// One link, /links/12 (Suspense: the page reads the id from the URL)
export default function LinkPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <LinkDetailView />
    </Suspense>
  );
}
