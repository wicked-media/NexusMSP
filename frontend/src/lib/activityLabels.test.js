import { activityLabel } from "./activityLabels";

test("an action name becomes a short readable label", () => {
  expect(activityLabel({ action: "proxmox_inventory_sync_failed" })).toBe("Proxmox inventory sync failed");
  expect(activityLabel({ action: "client_note_added" })).toBe("Client note added");
  expect(activityLabel({ action: "backup_verification_requested" })).toBe("Backup verification requested");
});

test("sign-in, remote and vendor actions read as plain words", () => {
  expect(activityLabel({ action: "auth.login_failed" })).toBe("Sign-in failed");
  expect(activityLabel({ action: "auth.login_blocked" })).toBe("Sign-in blocked");
  expect(activityLabel({ action: "remote_connected" })).toBe("Remote session connected");
  expect(activityLabel({ action: "revealed_from_hudu" })).toBe("Revealed from Hudu");
  expect(activityLabel({ action: "m365_licence_reviewed" })).toBe("Microsoft 365 licence reviewed");
});

test("an unknown action still gets a label without underscores", () => {
  expect(activityLabel({ action: "an_unseen_action" })).toBe("An unseen action");
});

test("a recorded description stays the row text", () => {
  expect(activityLabel({ action: "microsoft_action_previewed", description: "Tess previewed Isolate device for Acme Dental" })).toBe(
    "Tess previewed Isolate device for Acme Dental",
  );
  expect(activityLabel({ message: "Ticket escalated to on-call" })).toBe("Ticket escalated to on-call");
  expect(activityLabel({})).toBe("Recorded operational activity");
});
