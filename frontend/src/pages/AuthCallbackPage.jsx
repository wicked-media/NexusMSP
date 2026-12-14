import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import axios from "axios";
import { API, useAuth } from "@/App";
import { toast } from "sonner";
import { Loader2, CheckCircle, XCircle } from "lucide-react";

export default function AuthCallbackPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { loginWithToken } = useAuth();
  const [status, setStatus] = useState("processing");
  const processed = useRef(false);

  useEffect(() => {
    // Signing in changes auth context and re-renders this page, and StrictMode
    // runs effects twice. One handoff must mint exactly one session.
    if (processed.current) return;
    processed.current = true;

    const processCallback = async () => {
      const token = searchParams.get("token");
      const provider = searchParams.get("provider");
      const error = searchParams.get("sso_error");

      const failLogin = (message) => {
        setStatus("error");
        toast.error(message);
        setTimeout(() => navigate("/login", { replace: true }), 2000);
      };

      if (error) {
        failLogin(`SSO Error: ${error.replace(/_/g, " ")}`);
        return;
      }

      // The preview proxy can drop the query string that used to carry the
      // session token, which stranded the panel here on the sign-in page. The
      // preview harness therefore hands off this bare path and the browser
      // exchanges it for a session over a same-origin POST. That route exists
      // only in a test runtime: it answers 404 everywhere else, and the
      // production SSO path above still arrives with its token in the query.
      let sessionToken = token;
      if (!sessionToken) {
        if (provider) {
          // A provider callback without its token is a failed SSO handoff, not
          // a preview handoff, so it must not claim preview sign-in is off.
          failLogin("No authentication token received");
          return;
        }
        try {
          const response = await axios.post(`${API}/auth/preview-session`);
          sessionToken = response.data?.token || null;
        } catch (previewError) {
          const statusCode = previewError.response?.status;
          failLogin(
            statusCode === 404 || statusCode === 403
              ? "Preview sign-in is not enabled on this deployment"
              : "No authentication token received"
          );
          return;
        }
      }

      if (!sessionToken) {
        failLogin("No authentication token received");
        return;
      }

      const method = provider || (token ? "SSO" : "preview");
      try {
        await loginWithToken(sessionToken);
        setStatus("success");
        toast.success(`Signed in with ${method}`);
        setTimeout(() => navigate("/", { replace: true }), 500);
      } catch {
        failLogin("Failed to authenticate");
      }
    };

    processCallback();
  }, [searchParams, navigate, loginWithToken]);

  return (
    <div className="min-h-screen bg-[#0a0a0f] flex items-center justify-center" data-testid="auth-callback-page">
      <div className="text-center space-y-4">
        {status === "processing" && (
          <>
            <Loader2 className="w-10 h-10 text-emerald-500 animate-spin mx-auto" />
            <p className="text-zinc-400 text-sm">Completing sign-in...</p>
          </>
        )}
        {status === "success" && (
          <>
            <CheckCircle className="w-10 h-10 text-emerald-500 mx-auto" />
            <p className="text-zinc-300 text-sm">Authenticated! Redirecting...</p>
          </>
        )}
        {status === "error" && (
          <>
            <XCircle className="w-10 h-10 text-red-500 mx-auto" />
            <p className="text-zinc-400 text-sm">Authentication failed. Redirecting to login...</p>
          </>
        )}
      </div>
    </div>
  );
}
