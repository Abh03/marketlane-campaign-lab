"use strict";

const scope = document.body.dataset.classroomScope;
const form = document.getElementById("classroom-invite");
const feedback = document.getElementById("classroom-feedback");
let busy = false;

async function refreshRecipients() {
  const response = await fetch(location.href, {cache: "no-store"});
  if (!response.ok) throw new Error("Could not reload recipient statuses.");
  const copy = new DOMParser().parseFromString(await response.text(), "text/html");
  document.getElementById("classroom-recipient-panel")
    .replaceWith(copy.getElementById("classroom-recipient-panel"));
}

async function perform(action, data) {
  if (busy) return false;
  busy = true;
  feedback.classList.remove("error");
  feedback.textContent = "Working…";
  try {
    if (action === "refresh") {
      await refreshRecipients();
      feedback.textContent = "Recipient statuses updated.";
      return true;
    }
    const response = await fetch(`/api/classroom/${scope}/${action}`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...data, operator_token: document.getElementById("classroom-token").value}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The request did not complete.");
    const messages = {
      VERIFICATION_PROVIDER_ACCEPTED: "Invitation accepted by the email provider. Waiting for opt-in.",
      VERIFICATION_REJECTED: "The email provider rejected the invitation.",
      VERIFICATION_UNCERTAIN: "The invitation status is uncertain. Check the sender’s mailbox before retrying.",
      APPROVED: "Demo email approved for this recipient.",
      ACCEPTED: "Demo email accepted by the email provider.",
      REJECTED: "The email provider rejected the demo email.",
      UNCERTAIN: "The provider outcome is uncertain. Check before retrying.",
      QUEUED: "The demo email is queued until after quiet hours.",
      OPTED_OUT: "Opt-out recorded.",
    };
    feedback.textContent = messages[result.status] || result.status;
    await refreshRecipients();
    return result.status === "VERIFICATION_PROVIDER_ACCEPTED";
  } catch (error) {
    feedback.textContent = error.message;
    feedback.classList.add("error");
    return false;
  } finally {
    busy = false;
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const sent = await perform("invite", {
    alias: document.getElementById("classroom-alias").value,
    email: document.getElementById("classroom-email").value,
    group: document.getElementById("classroom-group").value,
    requested: document.getElementById("classroom-requested").checked,
  });
  if (sent) form.reset();
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("#classroom-recipient-panel button[data-action]");
  if (button) perform(button.dataset.action, {alias: button.dataset.alias});
});
