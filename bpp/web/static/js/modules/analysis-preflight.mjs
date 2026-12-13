// @ts-check
/**
 * Analyze pre-flight: the ML-model download/consent gate shown before
 * an analyze run, plus the "open Models settings" action its banner
 * links to. Split out of analysis.mjs for the 500-LOC cap.
 */

import { registerAction } from "./action-registry.mjs";
import { apiFetch } from "./api-client.mjs";
import { attributionSectionHTML } from "./attribution-consent.mjs";
import { isSmartSearchFile, recordClipChoice, smartSearchSectionHTML } from "./clip-consent.mjs";
import { notifyModelsChanged } from "./models-changed.mjs";
import { esc } from "./text-format.mjs";
import { toastError } from "./toast.mjs";

// Friendly capability label for blocked entries — the registry's
// display_name is technical ("Ultralytics YOLOv11n (pet detection,
// AGPL-3.0)") whereas the user just needs to know which feature is
// missing. Map the kind to the user-facing capability name.
const _KIND_LABEL = {
  face_embedder: "Face recognition",
  face_detector: "Face detection",
  face_landmarker: "Expression scoring",
  hand_landmarker: "Hand filter",
  pose_estimator: "Pose estimation",
  segmenter: "Subject segmentation",
  semantic_search: "Semantic search",
  pet_detector: "Pet detection",
  nudity_classifier: "Content filter",
  inpainter: "AI object removal",
};

/**
 * Pure: the pre-flight "Optional features available" label for one
 * blocked entry from ``/api/v1/models/pending``.
 *
 * - A non-default, research-only extra (e.g. SCRFD) reads as an
 *   optional extra, so it never implies the core capability is missing.
 * - A stale acceptance (``reason: "needs_reaccept"``) says so — the
 *   feature was on and has stopped until the user re-accepts.
 *
 * @param {{kind?: string, name?: string, reason?: string, from_plugin?: boolean,
 *          research_only?: boolean, default_for_kind?: boolean}} b
 * @returns {string}
 */
export function blockedItemLabel(b) {
  const cap = _KIND_LABEL[b.kind || ""] || b.name || "Optional model";
  // A plugin model is named as itself — its kind may match a built-in
  // capability (e.g. face_detector) that is working fine.
  let label = b.from_plugin
    ? `Plugin model: ${b.name}`
    : b.research_only && !b.default_for_kind
      ? `Extra ${cap.toLowerCase()} (optional, research-only)`
      : cap;
  if (b.reason === "needs_reaccept") label += " — license terms updated, re-accept to turn back on";
  return label;
}

/**
 * Pure: the pre-flight banner for the entries analysis will run
 * without. These are OPTIONAL features the user can enable, not
 * blockers: "Needs your review before use" read contradictorily with
 * the next line saying "analysis will run without it". A feature that
 * WAS on and stopped because its license terms changed is not "available"
 * though — it was turned off, and the title says so.
 *
 * @param {Array<{reason?: string}>} analyzeBlocked
 * @returns {string} "" when nothing is blocked
 */
export function blockedBannerHTML(analyzeBlocked) {
  if (!analyzeBlocked.length) return "";
  const offCount = analyzeBlocked.filter((b) => b.reason === "needs_reaccept").length;
  const otherCount = analyzeBlocked.length - offCount;
  // Never-enabled extras next to a turned-off one: say both, so the
  // heading doesn't claim an extra that was never on got turned off.
  // Singular / plural follow the counts, like the closing "it / them".
  const off = offCount === 1 ? "A feature was turned off" : "Some features were turned off";
  const title =
    offCount === 0
      ? "Optional features available"
      : otherCount === 0
        ? off
        : `${off}; ${otherCount === 1 ? "another is" : "others are"} available`;
  const reacceptHint =
    offCount === 0
      ? ""
      : offCount === 1
        ? "Its license terms were updated since you accepted them — it is off until you re-accept. "
        : "Some license terms were updated since you accepted them — those features are off until you re-accept. ";
  return `<div class="ml-consent-blocked">
        <p class="ml-consent-blocked-title">${title}</p>
        <ul class="ml-consent-blocked-list">${analyzeBlocked
          .map((b) => `<li>${esc(blockedItemLabel(b))}</li>`)
          .join("")}</ul>
        <p class="ml-consent-blocked-hint">${reacceptHint}To enable, review the license in <a href="#" class="ml-consent-blocked-link" data-action="openModelsSettings">Settings → Models</a>. Analysis will run without ${analyzeBlocked.length === 1 ? "it" : "them"} for now.</p>
      </div>`;
}

/**
 * Size shown for one pending download. A plugin model's size comes from
 * its registry entry's ``expected_download_size_bytes``; 0 = not declared.
 * @param {number} mb
 * @returns {string}
 */
export function downloadSizeLabel(mb) {
  if (!mb) return "size unknown";
  return mb >= 1 ? `${Math.round(mb)} MB` : `${(mb * 1024).toFixed(0)} KB`;
}

/**
 * Total shown in the download prompt. A plugin model whose registry entry
 * declares no size counts as unknown — say so instead of understating.
 * @param {number} totalMb
 * @param {boolean} anyUnknown
 * @returns {string}
 */
export function downloadTotalLabel(totalMb, anyUnknown) {
  if (!totalMb) return anyUnknown ? "size unknown" : "0 MB";
  const known = totalMb >= 100 ? `${Math.round(totalMb)} MB` : `${totalMb.toFixed(1)} MB`;
  return anyUnknown ? `${known} + plugin models of unknown size` : known;
}

/**
 * Pure: the pre-flight OK button, naming what will download and its
 * size (nothing large downloads behind a plain "Analyze").
 *
 * @param {{downloadMb: number, anyUnknown?: boolean, bundle: boolean, accepted: boolean}} s
 *   ``downloadMb``: what downloads with the current choices (the other
 *   models, the attribution ones once accepted, smart search if ticked);
 *   ``bundle``: the dialog has the attribution step; ``accepted``: ticked.
 * @returns {string}
 */
export function preflightOkLabel({ downloadMb, anyUnknown = false, bundle, accepted }) {
  const size = downloadMb ? downloadTotalLabel(downloadMb, anyUnknown) : "";
  // Only plugin models of unknown size: no number to show.
  const dl = size ? `download ${size}` : anyUnknown ? "download" : "";
  const Dl = dl && `D${dl.slice(1)}`;
  if (bundle && !accepted) return dl ? `${Dl} & analyze without them` : "Analyze without them";
  if (bundle) return dl ? `Accept, ${dl} & analyze` : "Accept & analyze";
  return dl ? `${Dl} & analyze` : "Analyze";
}

/**
 * Show the ML-model consent / download gate before analyze. Returns
 * true if the user consented (or there was nothing to consent to) and
 * analyze should proceed; false if they cancelled.
 * @returns {Promise<boolean>}
 */
export async function analyzePreflightConsent() {
  /** @type {any} */
  const win = window;
  // ML download consent.
  //
  // ML models (face detection / recognition, scoring, optional CLIP +
  // pets) are pulled from public hosts on first use and cached at
  // ~/.cache/bpp. Inference runs on-device, but we shouldn't silently
  // make network calls to GitHub / google / huggingface on someone's
  // first analyze click. Ask explicitly, and show exactly which models
  // and which hosts so the user can give informed consent.
  //
  // The consent gate fires whenever the pending list is non-empty —
  // adding a new model later (or the user enabling CLIP) triggers a
  // fresh consent for the new entries instead of relying on a stale
  // "I already agreed once" flag. No persistent flag needed.
  try {
    // The attribution bundle is the combined license step for the
    // built-in Apache / BSD-style models; a failure to load it just
    // drops that section (the models stay off, as before).
    const [data, bundle] = await Promise.all([
      apiFetch("/api/v1/models/pending"),
      apiFetch("/api/v1/model-registry/acceptance/attribution-bundle").catch((e) => {
        console.warn("Failed to load the attribution bundle:", e);
        return null;
      }),
    ]);
    const pending = (data && data.models) || [];
    const blocked = (data && data.blocked) || [];
    // Downloads that happen only if the user accepts the bundle below.
    const attributionDownloads = (data && data.attribution) || [];
    const bundleModels = (bundle && bundle.models) || [];
    if (pending.length > 0 || blocked.length > 0 || bundleModels.length > 0) {
      const { title, bodyHTML, sizes } = _consentDialog(data, bundle);
      let accepted = false;
      let includeClip = false;
      const okLabel = () =>
        preflightOkLabel({
          downloadMb:
            sizes.otherMb + (accepted ? sizes.attributionMb : 0) + (includeClip ? sizes.clipMb : 0),
          anyUnknown: sizes.anyUnknown,
          bundle: bundleModels.length > 0,
          accepted,
        });
      // appConfirm renders synchronously, so the checkboxes exist now.
      const answer = win.appConfirm?.(title, null, { okLabel: okLabel(), bodyHTML });
      const relabel = () => {
        const okBtn = document.getElementById("confirm-ok");
        if (okBtn) okBtn.textContent = okLabel();
      };
      const box = /** @type {HTMLInputElement | null} */ (document.getElementById("ml-attr-ack"));
      box?.addEventListener("change", () => {
        accepted = box.checked;
        relabel();
      });
      // Smart search (about 600 MB) is its own choice, unticked to start.
      // Ticked = download it with this analysis. Unticked records nothing:
      // only the smart search prompt's Skip button skips it for good (it
      // asks after the analysis). The server leaves the box out once the
      // answer is already yes.
      const clipBox = /** @type {HTMLInputElement | null} */ (
        document.getElementById("ml-clip-ack")
      );
      includeClip = !!clipBox?.checked;
      clipBox?.addEventListener("change", () => {
        includeClip = clipBox.checked;
        relabel();
      });
      const ok = await answer;
      if (!ok) return false;
      if (accepted && !(await _confirmAttributionBundle(bundleModels, box))) return false;
      // A failure here is toasted; analysis still runs (without smart
      // search, as the server won't fetch it unapproved).
      if (clipBox && includeClip) await recordClipChoice("download");
    }
  } catch (e) {
    // If the manifest endpoint is unreachable, fall back to the old
    // generic prompt so the user is still asked before downloads
    // happen — degraded UX, not silent network calls. Surface the
    // failure reason in a faint footer so a maintainer testing a
    // misconfigured build (and bug-report screenshots from users)
    // carry the breadcrumb instead of hiding it in browser DevTools.
    console.warn("Failed to load model manifest:", e);
    const ok = await _degradedConsent(win, e);
    if (!ok) return false;
  }
  return true;
}

/**
 * The consent dialog's title, OK label and body for what the pending
 * list says is pending and blocked, and what the attribution bundle
 * holds.
 * @param {any} data  the /api/v1/models/pending response
 * @param {any} bundle  the attribution bundle, or null
 */
function _consentDialog(data, bundle) {
  // Smart search gets its own section with a skip checkbox.
  const clipFiles = (data.models || []).filter(isSmartSearchFile);
  const pending = (data.models || []).filter((m) => !isSmartSearchFile(m));
  const blocked = data.blocked || [];
  // Downloads that happen only if the user accepts the bundle below.
  const attributionDownloads = data.attribution || [];
  const bundleModels = (bundle && bundle.models) || [];
  const clipMb = clipFiles.reduce((sum, m) => sum + (m.size_mb || 0), 0);
  const otherMb = Math.max(0, (data.total_mb || 0) - clipMb);
  const totalMb = otherMb + (data.attribution_mb || 0);
  const totalLabel = downloadTotalLabel(
    totalMb,
    [...pending, ...attributionDownloads].some((m) => !m.size_mb),
  );
  const row = (m, suffix) => {
    const sizeLabel = downloadSizeLabel(m.size_mb);
    return `<li>
        <span class="ml-name">${esc(m.name)}</span>
        <span class="ml-meta">${esc(sizeLabel)} · ${esc(m.host)}${suffix}</span>
      </li>`;
  };
  const rows =
    pending.map((m) => row(m, "")).join("") +
    attributionDownloads.map((m) => row(m, " · only if you accept its license below")).join("");
  const allDownloads = pending.length + attributionDownloads.length;
  // Kinds analyze actually exercises — used to split blocked
  // entries into "this affects what analysis can do" vs
  // "irrelevant to analysis." Inpainting (LaMa) is the user's
  // manual editor flow, NOT analyze, so it shouldn't appear in
  // the analyze pre-flight at all.
  const _ANALYZE_KINDS = new Set([
    "face_embedder",
    "face_detector",
    "semantic_search",
    "pet_detector",
    "nudity_classifier",
  ]);
  // Plugin models are shown whatever their kind — they're held back
  // by their license just like the built-ins, and must say so.
  const analyzeBlocked = blocked.filter((b) => _ANALYZE_KINDS.has(b.kind) || b.from_plugin);

  const blockedBanner = blockedBannerHTML(analyzeBlocked);
  // Intros — drop "Required" because none of these models are
  // strictly required (analyze runs with whatever is on disk +
  // accepted, falling back when something is missing). The
  // older "Required ML models will download now" implied
  // mandatory + contradicted the cancel button.
  let downloadBody;
  if (allDownloads) {
    downloadBody = `<p class="ml-consent-intro">These models will download to your machine (${esc(totalLabel)}). Cached locally, no photos leave your machine.</p>
        <ul class="ml-consent-list">${rows}</ul>`;
  } else if (analyzeBlocked.length || clipFiles.length) {
    // Analyze runs given current state — describe that
    // honestly, the banner below offers the optional features.
    downloadBody = `<p class="ml-consent-intro">Analysis runs on your device — no photos leave your machine.</p>`;
  } else {
    downloadBody = `<p class="ml-consent-intro">Ready to analyze. Runs on your device — no photos leave your machine.</p>`;
  }
  const attributionHTML = bundleModels.length ? attributionSectionHTML(bundle) : "";
  const clipHTML = clipFiles.length ? smartSearchSectionHTML(clipFiles) : "";
  const bodyHTML = downloadBody + clipHTML + attributionHTML + blockedBanner;
  const title = allDownloads || clipFiles.length ? "Download ML models?" : "Start analysis?";
  const sizes = {
    otherMb,
    attributionMb: data.attribution_mb || 0,
    clipMb,
    anyUnknown: pending.some((m) => !m.size_mb),
  };
  return { title, bodyHTML, sizes };
}

/**
 * Record the user's acceptance of the attribution bundle. False (after
 * a toast) when the server refused.
 * @param {any[]} bundleModels
 * @param {HTMLInputElement | null} box
 */
async function _confirmAttributionBundle(bundleModels, box) {
  try {
    await apiFetch("/api/v1/model-registry/acceptance/attribution-bundle/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model_ids: bundleModels.map((m) => m.id),
        checkbox_responses: { [box?.dataset.checkboxId || ""]: true },
      }),
    });
    notifyModelsChanged();
    return true;
  } catch (e) {
    toastError("accept the model licenses", e);
    return false;
  }
}

/**
 * The manifest endpoint was unreachable: the generic prompt, so the user
 * is still asked before downloads happen — degraded UX, not silent
 * network calls. The failure reason rides in a faint footer so a
 * maintainer testing a misconfigured build (and bug-report screenshots
 * from users) carry the breadcrumb instead of hiding it in DevTools.
 * @param {any} win
 * @param {unknown} e
 */
function _degradedConsent(win, e) {
  const errMsg = /** @type {any} */ (e)?.message || String(e);
  const bodyHTML =
    `<p>Best Photo Picker will download ML models for face detection, scoring, ` +
    `and (optional) pets the first time it needs them. ` +
    `Cached at ~/.cache/bpp. Runs on-device — no data leaves your machine. ` +
    `Smart search (a larger download) asks separately.</p>` +
    `<p class="confirm-sub ml-consent-foot ml-consent-degraded">` +
    `Couldn't reach the model registry — using the generic prompt. ` +
    `(${esc(errMsg)})</p>`;
  return win.appConfirm?.(
    "Download ML models?",
    null,
    { okLabel: "Continue", cancelLabel: "Cancel", bodyHTML },
  );
}

/**
 * Open Settings → Models from the analyze pre-flight banner. Resolves
 * the confirm dialog as cancelled so analyze doesn't start, then
 * switches to the Models tab in the Settings modal. The user can
 * accept the license there and re-trigger analyze when ready.
 */
function openModelsSettings() {
  // Resolve the pre-flight confirm as cancelled — analyze MUST NOT
  // proceed while the user navigates to fix the licensing gap.
  /** @type {any} */ (window).resolveConfirm?.(false);
  /** @type {any} */ (window).showSettings?.("models");
}
registerAction("openModelsSettings", openModelsSettings);
