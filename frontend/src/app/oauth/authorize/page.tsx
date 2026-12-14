import { Suspense } from "react";
import { OAuthAuthorize } from "@/components/OAuthAuthorize";
import { PageLoading } from "@/components/ui";

// Login with Snip: the authorize page. An app like XYZ sends the browser here:
//   /oauth/authorize?response_type=code&client_id=…&redirect_uri=…&scope=openid email profile
//                   &state=…&nonce=…&code_challenge=…&code_challenge_method=S256
// It's the "authorization_endpoint" in Snip's discovery document.
// (Suspense: the page reads those values from the URL.)
export default function AuthorizePage() {
  return (
    <Suspense fallback={<PageLoading />}>
      <OAuthAuthorize />
    </Suspense>
  );
}
