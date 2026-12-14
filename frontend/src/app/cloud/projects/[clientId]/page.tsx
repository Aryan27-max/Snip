import { Suspense } from "react";
import { CloudProject } from "@/components/CloudProject";
import { PageLoading } from "@/components/ui";

// Snip Cloud: one project, /cloud/projects/snip_...
// (Suspense: the page reads the client ID from the URL, which isn't known until the request.)
export default function CloudProjectPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <CloudProject />
    </Suspense>
  );
}
