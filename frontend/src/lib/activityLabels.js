// Activity rows store a machine action name such as proxmox_inventory_sync_failed.
// A wallboard shows it to a technician on a screen across the room, so each row
// needs a short label. The raw name stays available to an administrator, who
// needs it to match a row against the Audit Trail.
const ACTIVITY_ACTION_LABELS = {
  // Sign-in rows carry an auth namespace that reads as jargon.
  "auth.login_failed": "Sign-in failed",
  "auth.login_blocked": "Sign-in blocked",
  "auth.login_throttled": "Sign-in throttled",
  "auth.mfa_failed": "MFA check failed",
  "auth.sessions_revoked": "Sessions revoked",
  "remote_connected": "Remote session connected",
};

// Words that a plain underscore split would lower-case or misspell.
const ACTIVITY_WORDS = {
  acronis: "Acronis",
  api: "API",
  cipp: "CIPP",
  dkim: "DKIM",
  dmarc: "DMARC",
  entra: "Entra",
  hudu: "Hudu",
  m365: "Microsoft 365",
  mfa: "MFA",
  proxmox: "Proxmox",
  rmm: "RMM",
  rustdesk: "RustDesk",
  sla: "SLA",
  spf: "SPF",
  stripe: "Stripe",
  unifi: "UniFi",
  voip: "VoIP",
  xero: "Xero",
  yeastar: "Yeastar",
};

function actionWords(value) {
  return String(value || "")
    .split(/[._\-\s]+/)
    .filter(Boolean)
    .map((word) => ACTIVITY_WORDS[word.toLowerCase()] || word.toLowerCase());
}

export function activityLabel(activity) {
  // Some writers record a human description instead of a message.
  const described = activity?.description || activity?.message;
  if (described) return String(described);

  const action = String(activity?.action || "").trim();
  if (action && ACTIVITY_ACTION_LABELS[action]) return ACTIVITY_ACTION_LABELS[action];

  const words = actionWords(action);
  if (words.length > 0) {
    const label = words.join(" ");
    return label.charAt(0).toUpperCase() + label.slice(1);
  }

  return "Recorded operational activity";
}
