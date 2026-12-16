import { Suspense } from "react";
import { LinksTable } from "@/components/LinksTable";
import { PageLoading } from "@/components/ui";

// Trash, /trash?workspace=3: deleted links, restorable for 30 days (the same table as Links, trash view)
export default function TrashPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <LinksTable trash />
    </Suspense>
  );
}
