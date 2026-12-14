import { Suspense } from "react";
import { LoginFlow } from "@/components/LoginFlow";
import { PageLoading } from "@/components/ui";

// Design page 2: the admin sign-in. Same backend routes; only admins get through.
export default function AdminLoginPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <LoginFlow admin />
    </Suspense>
  );
}
