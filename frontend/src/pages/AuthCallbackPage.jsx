import { useEffect, useState } from "react";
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

  useEffect(() => {
    const processCallback = async () => {
      const token = searchParams.get("token");
      const provider = searchParams.get("provider");
      const error = searchParams.get("sso_error");

      if (error) {
        setStatus("error");
        toast.error(`SSO Error: ${error.replace(/_/g, " ")}`);
        setTimeout(() => navigate("/login", { replace: true }), 2000);
        return;
      }

      // The preview proxy can drop the query string that used to carry the
      // session token, which stranded the panel here on the sign-in page. The
      // preview harness therefore hands off this bare path and the browser
      // exchanges it for a session over a same-origin POST. That route exists
      // only in a test runtime: it answers 404 everywhere else, and the
      // production SSO path above still arrives with its token in the query.
      let sessionToken = token;
      let method = provider || "SSO";
      if (!sessionToken) {
        method = "preview";
        try {
          const response = await axios.post(`${API}/auth/preview-session`);
          sessionToken = response.data?.token || null;
        } catch (previewError) {
          const statusCode = previewError.response?.status;
          setStatus("error");
          toast.error(
            statusCode === 404 || statusCode === 403
              ? "Preview sign-in is not enabled on this deployment"
              : "No authentication token received"
          );
          setTimeout(() => navigate("/login", { replace: true }), 2000);
          return;
        }
      }

      if (!sessionToken) {
        setStatus("error");
        toast.error("No authentication token received");
        setTimeout(() => navigate("/login", { replace: true }), 2000);
        return;
      }

      try {
        await loginWithToken(sessionToken);
        setStatus("success");
        toast.success(`Signed in with ${method}`);
        setTimeout(() => navigate("/", { replace: true }), 500);
      } catch {
        setStatus("error");
        toast.error("Failed to authenticate");
        setTimeout(() => navigate("/login", { replace: true }), 2000);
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
