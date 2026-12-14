import { Suspense } from "react";
import { GoogleCallback } from "@/components/GoogleCallback";
import { PageLoading } from "@/components/ui";

// Google sends the browser back here: /login/google?code=...&state=...
// This exact URL is GOOGLE_REDIRECT_URI and must be listed in Google Cloud.
// (Suspense: the page reads ?code= and ?state= from the URL.)
export default function GoogleCallbackPage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <GoogleCallback />
    </Suspense>
  );
}
