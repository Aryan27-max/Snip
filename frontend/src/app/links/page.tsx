import { Suspense } from "react";
import { LinksTable } from "@/components/LinksTable";
import { PageLoading } from "@/components/ui";

// Links, /links?workspace=3 (Suspense: the page reads ?workspace= from the URL)
export default function LinksPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <LinksTable />
    </Suspense>
  );
}
