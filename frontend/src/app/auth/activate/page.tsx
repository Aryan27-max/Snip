import { Suspense } from "react";
import { SetPasswordFlow } from "@/components/SetPasswordFlow";
import { PageLoading } from "@/components/ui";

// The invite email links here: /auth/activate?token=...  (design page 9)
export default function ActivatePage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <SetPasswordFlow purpose="invite" />
    </Suspense>
  );
}
