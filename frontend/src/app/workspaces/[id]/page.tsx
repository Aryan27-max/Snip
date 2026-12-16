import { Suspense } from "react";
import { WorkspaceDetail } from "@/components/WorkspaceDetail";
import { PageLoading } from "@/components/ui";

// One workspace, /workspaces/12
// (Suspense: the page reads the id from the URL, which isn't known until the request.)
export default function WorkspacePage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <WorkspaceDetail />
    </Suspense>
  );
}
