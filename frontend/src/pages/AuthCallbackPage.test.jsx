/* eslint-disable testing-library/no-unnecessary-act -- Native React createRoot requires act. */
import { StrictMode, act } from "react";
import { createRoot } from "react-dom/client";
import axios from "axios";
import { toast } from "sonner";

import AuthCallbackPage from "./AuthCallbackPage";

global.IS_REACT_ACT_ENVIRONMENT = true;

const mockLoginWithToken = jest.fn();
const mockNavigate = jest.fn();
const mockSearchParams = { current: new URLSearchParams() };

jest.mock("axios", () => ({ __esModule: true, default: { post: jest.fn() } }));
jest.mock(
  "@/App",
  () => ({
    __esModule: true,
    API: "http://api.test/api",
    useAuth: () => ({ loginWithToken: mockLoginWithToken }),
  }),
  { virtual: true },
);
jest.mock(
  "react-router-dom",
  () => ({
    __esModule: true,
    useNavigate: () => mockNavigate,
    useSearchParams: () => [mockSearchParams.current],
  }),
  { virtual: true },
);
jest.mock(
  "sonner",
  () => ({ __esModule: true, toast: { error: jest.fn(), success: jest.fn() } }),
  { virtual: true },
);

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function renderPage() {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <StrictMode>
        <AuthCallbackPage />
      </StrictMode>,
    );
  });
  await settle();
  return { root };
}

async function unmount(root) {
  await act(async () => {
    root.unmount();
  });
}

describe("AuthCallbackPage preview handoff", () => {
  beforeEach(() => {
    mockSearchParams.current = new URLSearchParams();
  });

  afterEach(() => {
    jest.clearAllMocks();
    document.body.innerHTML = "";
  });

  it("exchanges the bare callback once per mount, even under StrictMode", async () => {
    axios.post.mockResolvedValue({ data: { token: "preview-token" } });
    mockLoginWithToken.mockResolvedValue(undefined);

    const { root } = await renderPage();

    // StrictMode mounts, unmounts and remounts effects; one handoff is one POST.
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(axios.post).toHaveBeenCalledWith("http://api.test/api/auth/preview-session");
    expect(mockLoginWithToken).toHaveBeenCalledWith("preview-token");
    expect(toast.success).toHaveBeenCalledWith("Signed in with preview");

    await unmount(root);
  });

  it("says preview sign-in is disabled when the exchange is not served", async () => {
    axios.post.mockRejectedValue({ response: { status: 404 } });

    const { root } = await renderPage();

    expect(mockLoginWithToken).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("Preview sign-in is not enabled on this deployment");
    expect(document.body.textContent).toContain("Authentication failed");

    await unmount(root);
  });

  it("treats a provider callback without a token as a failed SSO handoff", async () => {
    mockSearchParams.current = new URLSearchParams("provider=google");

    const { root } = await renderPage();

    expect(axios.post).not.toHaveBeenCalled();
    expect(mockLoginWithToken).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("No authentication token received");
    expect(toast.error).not.toHaveBeenCalledWith(
      "Preview sign-in is not enabled on this deployment",
    );

    await unmount(root);
  });

  it("signs in with a query token without touching the preview route", async () => {
    mockSearchParams.current = new URLSearchParams("token=sso-token&provider=google");
    mockLoginWithToken.mockResolvedValue(undefined);

    const { root } = await renderPage();

    expect(axios.post).not.toHaveBeenCalled();
    expect(mockLoginWithToken).toHaveBeenCalledWith("sso-token");
    expect(toast.success).toHaveBeenCalledWith("Signed in with google");

    await unmount(root);
  });
});
