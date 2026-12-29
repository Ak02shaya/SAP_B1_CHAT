// static/mail_compose.js
// Handles mail intent detection, /api/v1/mail/compose calls, and the Approve/Copy preview card.

// PURPOSE: Regular expressions to detect whether a user prompt is asking to compose/send an email.
// WHY: Lets the frontend catch email requests immediately before running an unnecessary SAP HANA query.
// HOW: Matches any standard email address (e.g., manager@company.com) or mail action keywords.
const EMAIL_REGEX = /[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/;
const MAIL_KEYWORDS_REGEX = /\b(send|mail|email|draft|forward|share)\b/i;

// PURPOSE: Quick client-side check for email intent.
// WHY: Avoids calling the backend /classify endpoint on normal analytics questions (saves latency & tokens).
// HOW: Returns true if the prompt contains either an email address or a mail-related keyword.
function isMailRequest(promptText) {
  return EMAIL_REGEX.test(promptText) || MAIL_KEYWORDS_REGEX.test(promptText);
}

// PURPOSE: Ask the backend lightweight classifier whether the email request needs fresh database data.
// WHY: Separates "send the previous answer" (MAIL_ONLY -> /compose) from "fetch top brands and send" (NEEDS_DATA -> /ask).
// HOW: POSTs the instruction to /api/v1/mail/classify and returns true if needs_data is true; falls back to false on error.
async function classifyMailIntent(promptText) {
  try {
    const res = await fetch("/api/v1/mail/classify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction: promptText }),
    });
    if (!res.ok) return false;
    const data = await res.json();
    return Boolean(data.needs_data);
  } catch (err) {
    console.warn("Mail intent classification fallback to MAIL_ONLY:", err);
    return false;
  }
}

// PURPOSE: Generate an email preview card from the latest verified report summary (MAIL_ONLY flow).
// WHY: Reuses existing HANA conversation history without re-running SQL or loading business_rules.md.
// HOW: POSTs instruction, ids, and optional SQL to /api/v1/mail/compose, attaches u_id and sql to the response,
//      and passes it to renderEmailPreviewCard().
async function handleMailComposeFlow({
  promptText,
  u_id,
  chat_id,
  ws_id,
  summaryOverride = null,
  hasExcel = false,
  sql = null,
  defaultClient = "outlook",
}) {
  const includeRecentUpdates = /\b(all|combine|updated|include|above|everything)\b/i.test(promptText);
  const res = await fetch("/api/v1/mail/compose", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      instruction: promptText,
      u_id,
      chat_id,
      ws_id,
      summary_override: summaryOverride,
      has_excel: hasExcel,
      sql,
      include_recent_updates: includeRecentUpdates,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to generate email preview.");
  }

  const draft = await res.json();
  // Attach u_id and sql so the Approve buttons can create a draft with Excel attached even after a reload.
  draft.u_id = u_id;
  draft.sql = sql;
  renderEmailPreviewCard(draft, defaultClient);
}

// PURPOSE: Safely escape plain text before injecting it into the preview card HTML.
// WHY: Prevents special characters (<, >, &) in email subjects, addresses, or bodies from breaking HTML or causing XSS.
// HOW: Assigns textContent on a detached <div> and reads back the escaped innerHTML string.
function escapeMailHtml(text) {
  const div = document.createElement("div");
  div.textContent = text || "";
  return div.innerHTML;
}

// PURPOSE: Render the interactive "Email Ready to Send" preview card inside the chat list.
// WHY: Gives the user a clean, readable preview of To, Subject, and Body with explicit approval before opening Gmail/Outlook.
// HOW: Builds the card DOM, wires Approve & Open Gmail / Outlook to openProviderDraft(), wires Copy Body to the clipboard,
//      and appends the card to #messages-list.
function renderEmailPreviewCard(draft, defaultClient = "outlook") {
  const messagesList = document.getElementById("messages-list");
  if (!messagesList) return;

  const card = document.createElement("div");
  card.className = "email-preview-card";

  card.innerHTML = `
    <div class="email-preview-header">Email Ready to Send</div>
    <div class="email-preview-field"><strong>To:</strong> ${escapeMailHtml(draft.to || "(not specified)")}</div>
    <div class="email-preview-field"><strong>Subject:</strong> ${escapeMailHtml(draft.subject || "SAP Business One Report")}</div>
    <pre class="email-preview-body">${escapeMailHtml(draft.body || "")}</pre>
    <div class="email-preview-actions">
      <button type="button" class="btn-approve-gmail">Approve & Open Gmail</button>
      <button type="button" class="btn-approve-outlook">Approve & Open Outlook</button>
      <button type="button" class="btn-copy">Copy Body</button>
    </div>
  `;

  // PURPOSE: Create a real Gmail or Outlook draft (with optional Excel attachment built in RAM) and open it.
  // WHY: Drafts from /api/v1/ask don't hit /compose first, so calling /{provider}/draft on click ensures the
  //      draft body and Excel file are actually attached instead of opening an empty OAuth login redirect.
  // HOW: If fallbackUrl is already a real draft link, open it directly. Otherwise POST the draft payload to
  //      /api/v1/mail/{provider}/draft; if 401 (not logged in yet), redirect to the OAuth login URL.
  async function openProviderDraft(provider, fallbackUrl) {
    if (fallbackUrl && !fallbackUrl.includes("/login")) {
      window.open(fallbackUrl, "_blank", "noopener,noreferrer");
      return;
    }

    const res = await fetch(`/api/v1/mail/${provider}/draft`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        u_id: draft.u_id || Number(sessionStorage.getItem("sap_u_id")),
        to: draft.to || "",
        subject: draft.subject || "SAP Business One Report",
        body: draft.body || "",
        sql: draft.sql || null,
        question: draft.subject || null,
      }),
    });

    if (res.status === 401) {
      window.open(fallbackUrl, "_blank", "noopener,noreferrer");
      return;
    }

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Could not create ${provider} draft.`);
    }

    const data = await res.json();
    if (data.web_link) {
      window.open(data.web_link, "_blank", "noopener,noreferrer");
    }
  }

  // Approve & Open Gmail -> create/open Gmail draft or start Google OAuth
  card.querySelector(".btn-approve-gmail").addEventListener("click", async () => {
    try {
      await openProviderDraft("gmail", draft.gmail_url);
    } catch (err) {
      if (typeof showAppToast === "function") showAppToast(err.message, "error");
    }
  });

  // Approve & Open Outlook -> create/open Outlook draft or start Microsoft OAuth
  card.querySelector(".btn-approve-outlook").addEventListener("click", async () => {
    try {
      await openProviderDraft("outlook", draft.outlook_url);
    } catch (err) {
      if (typeof showAppToast === "function") showAppToast(err.message, "error");
    }
  });

  // Copy Body -> copies plain-text email body to clipboard with brief button feedback
  card.querySelector(".btn-copy").addEventListener("click", async (e) => {
    await navigator.clipboard.writeText(draft.body || "");
    const btn = e.currentTarget;
    btn.textContent = "Copied!";
    setTimeout(() => { btn.textContent = "Copy Body"; }, 1500);
  });

  messagesList.appendChild(card);
}