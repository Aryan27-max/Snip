import { Suspense } from "react";
import { SetPasswordFlow } from "@/components/SetPasswordFlow";
import { PageLoading } from "@/components/ui";

// The reset email links here: /auth/reset-password?token=...
export default function ResetPasswordPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <SetPasswordFlow purpose="reset" />
    </Suspense>
  );
}
