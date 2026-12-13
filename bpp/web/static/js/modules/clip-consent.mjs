// @ts-check
/**
 * Consent for the smart search (CLIP) download, about 600 MB.
 *
 * Nothing downloads until the owner says yes. The prompt shows each
 * file with its size and host and says what smart search is for; the
 * answer is stored on the server (POST /api/v1/clip/download-consent):
 * "download" is remembered as a yes, "skip" turns the Smart search
 * switch off, so the prompt doesn't come back after every import. The
 * server refuses the download (409 ``consent_needed``) without a yes.
 *
 * Used by the automatic start after an import or analysis
 * (faces-extraction.mjs), the Compute button (clip.mjs) and, as a
 * checkbox section, the Analyze prompt (analysis-preflight.mjs).
 */

import { apiFetch } from "./api-client.mjs";
import { confirmWasDismissed } from "./dialogs.mjs";
import { notifyModelsChanged } from "./models-changed.mjs";
import { loadSettings } from "./settings-client.mjs";
import { esc } from "./text-format.mjs";
import { toast, toastError } from "./toast.mjs";

/** The registry ``kind`` of the smart search model files. */
export const SMART_SEARCH_KIND = "semantic_search";

export const SMART_SEARCH_PURPOSE =
  "Smart search finds photos from a description, like “beach at sunset”, " +
  "and helps spot look-alike shots.";

export const SMART_SEARCH_WITHOUT =
  "Everything else works without it: scoring, faces, picks and export. " +
  "You can turn it on later in Settings → Models.";

/**
 * @typedef {{name: string, size_mb: number, host: string, kind?: string}} DownloadFile
 * @typedef {{needs_consent: boolean, consent: string | null, enabled: boolean,
 *            files: DownloadFile[], total_mb: number}} ClipConsentState
 */

/**
 * Pure: is this pending download part of smart search?
 * @param {{kind?: string}} m
 * @returns {boolean}
 */
export function isSmartSearchFile(m) {
  return m?.kind === SMART_SEARCH_KIND;
}

/**
 * Pure: "578 MB" (whole MB from 100 up, one decimal below).
 * @param {number} mb
 * @returns {string}
 */
export function smartSearchSizeLabel(mb) {
  if (!mb) return "size unknown";
  return mb >= 100 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`;
}

/**
 * Pure: one list row per file, the same rows the Analyze prompt uses.
 * @param {DownloadFile[]} files
 * @returns {string}
 */
export function smartSearchRowsHTML(files) {
  return files
    .map((f) => {
      const size =
        f.size_mb >= 1 ? `${Math.round(f.size_mb)} MB` : `${(f.size_mb * 1024).toFixed(0)} KB`;
      return `<li>
        <span class="ml-name">${esc(f.name)}</span>
        <span class="ml-meta">${esc(size)} · ${esc(f.host)}</span>
      </li>`;
    })
    .join("");
}

/**
 * Pure: the body of the smart search prompt.
 * @param {DownloadFile[]} files
 * @param {number} totalMb
 * @returns {string}
 */
export function clipConsentBodyHTML(files, totalMb) {
  return `<p class="ml-consent-intro">${esc(SMART_SEARCH_PURPOSE)} It needs a one-time download (${esc(smartSearchSizeLabel(totalMb))}), cached on your machine. Your photos never leave it.</p>
    <ul class="ml-consent-list">${smartSearchRowsHTML(files)}</ul>
    <p class="confirm-sub ml-consent-foot">${esc(SMART_SEARCH_WITHOUT)}</p>`;
}

/**
 * Pure: the Analyze prompt's smart search section — the files plus one
 * checkbox to include them, unticked to start (a 600 MB download is
 * never the default). Left unticked, nothing is recorded: the prompt
 * after the analysis asks, and only its Skip button skips for good.
 * @param {DownloadFile[]} files
 * @returns {string}
 */
export function smartSearchSectionHTML(files) {
  const total = files.reduce((s, f) => s + (f.size_mb || 0), 0);
  return `<div class="ml-consent-attribution ml-consent-clip">
    <p class="ml-consent-blocked-title">Smart search (optional)</p>
    <p class="confirm-sub">${esc(SMART_SEARCH_PURPOSE)}</p>
    <ul class="ml-consent-list">${smartSearchRowsHTML(files)}</ul>
    <label class="ml-consent-ack">
      <input type="checkbox" id="ml-clip-ack">
      <span>Download smart search too (${esc(smartSearchSizeLabel(total))})</span>
    </label>
    <p class="confirm-sub">Left unticked, analysis runs without it and you can decide afterwards. ${esc(SMART_SEARCH_WITHOUT)}</p>
  </div>`;
}

/**
 * Store the owner's answer on the server. "skip" also turns the Smart
 * search switch off; the settings cache and Settings → Models refresh
 * so they show it. False (after a toast) when the server refused.
 * @param {"download" | "skip"} choice
 * @returns {Promise<boolean>}
 */
export async function recordClipChoice(choice) {
  try {
    await apiFetch("/api/v1/clip/download-consent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice }),
    });
  } catch (e) {
    toastError(
      choice === "download" ? "allow the smart search download" : "turn smart search off",
      e,
    );
    return false;
  }
  await loadSettings();
  notifyModelsChanged();
  return true;
}

/**
 * Ask before the smart search download, unless nothing needs
 * downloading or the owner already said yes. Resolves true when the
 * extraction may start.
 *
 * ``remember`` (the automatic start after an import or analysis): a
 * "Skip" click is stored and turns smart search off, so the prompt
 * doesn't come back. Esc or a backdrop click means "ask me later":
 * nothing is stored. Without ``remember`` (the Compute button) "Not
 * now" changes nothing.
 *
 * @param {{remember?: boolean}} [opts]
 * @returns {Promise<boolean>}
 */
export async function ensureClipConsent(opts = {}) {
  const remember = !!opts.remember;
  /** @type {ClipConsentState} */
  let state;
  try {
    state = await apiFetch("/api/v1/clip/download-consent");
  } catch (e) {
    // Can't tell what would download: don't start it. The Compute
    // button stays available, so nothing is lost.
    console.warn("Couldn't read the smart search download state:", e);
    return false;
  }
  if (!state || !state.needs_consent) return true;
  /** @type {any} */
  const win = window;
  const ok = await win.appConfirm?.("Download the smart search model?", null, {
    okLabel: `Download (${smartSearchSizeLabel(state.total_mb)})`,
    cancelLabel: remember ? "Skip" : "Not now",
    bodyHTML: clipConsentBodyHTML(state.files || [], state.total_mb),
  });
  if (ok) return recordClipChoice("download");
  const askLater = confirmWasDismissed();
  if (remember && !askLater && (await recordClipChoice("skip"))) {
    toast("Smart search is off. Turn it on any time in Settings → Models.");
  }
  return false;
}
