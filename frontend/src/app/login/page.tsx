import { Suspense } from "react";
import { LoginFlow } from "@/components/LoginFlow";
import { PageLoading } from "@/components/ui";

// Design page 7: member sign-in. (Suspense: the form reads ?email= and ?expired= from the URL.)
export default function LoginPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <LoginFlow />
    </Suspense>
  );
}
