// @ts-check
/**
 * The smart search (CLIP) download, about 600 MB, waits for the owner's
 * yes: the prompt after an import or analysis, the Analyze prompt's
 * checkbox, and the face prompt that must not list it.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { analyzePreflightConsent } from "../bpp/web/static/js/modules/analysis-preflight.mjs";
import {
  clipConsentBodyHTML,
  isSmartSearchFile,
  smartSearchSectionHTML,
  smartSearchSizeLabel,
} from "../bpp/web/static/js/modules/clip-consent.mjs";
import { _maybeStartClip, startFaceExtraction } from "../bpp/web/static/js/modules/faces.mjs";
import { appConfirm, resolveConfirm } from "../bpp/web/static/js/modules/dialogs.mjs";
import { _setDbSettings } from "../bpp/web/static/js/modules/settings-client.mjs";

/** @param {object} body */
function jsonResp(body) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

const CLIP_FILES = [
  { name: "CLIP visual encoder", size_mb: 336, host: "huggingface.co", kind: "semantic_search" },
  { name: "CLIP text encoder", size_mb: 242, host: "huggingface.co", kind: "semantic_search" },
];
const YUNET = {
  name: "YuNet face detection",
  size_mb: 0.3,
  host: "media.githubusercontent.com",
  kind: "face_detector",
};

beforeEach(() => {
  document.body.innerHTML = `<div id="toast-container"></div><div class="confirm-dialog"></div>`;
  _setDbSettings({});
  /** @type {any} */ (window).faceRecognitionAvailable = true;
  /** @type {any} */ (window).showStatusProgress = vi.fn();
  /** @type {any} */ (window).hideStatusProgress = vi.fn();
  /** @type {any} */ (globalThis).EventSource = class {
    constructor() {
      /** @type {any} */
      this.onmessage = null;
      /** @type {any} */
      this.onerror = null;
    }
    close() {}
  };
});

afterEach(() => {
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  for (const k of [
    "faceRecognitionAvailable",
    "showStatusProgress",
    "hideStatusProgress",
    "appConfirm",
  ]) {
    delete (/** @type {any} */ (window)[k]);
  }
});

describe("pure helpers", () => {
  test("smart search files are recognised by their kind", () => {
    expect(isSmartSearchFile(CLIP_FILES[0])).toBe(true);
    expect(isSmartSearchFile(YUNET)).toBe(false);
    expect(isSmartSearchFile({})).toBe(false);
  });

  test("sizes: whole MB from 100 up", () => {
    expect(smartSearchSizeLabel(578)).toBe("578 MB");
    expect(smartSearchSizeLabel(12.34)).toBe("12.3 MB");
    expect(smartSearchSizeLabel(0)).toBe("size unknown");
  });

  test("the prompt names each file, its size and host, and what works without it", () => {
    const html = clipConsentBodyHTML(CLIP_FILES, 578);
    expect(html).toContain("CLIP visual encoder");
    expect(html).toContain("242 MB");
    expect(html).toContain("huggingface.co");
    expect(html).toContain("578 MB");
    expect(html).toMatch(/Everything else works without it/);
  });

  test("the Analyze prompt's checkbox starts unticked: no large download by default", () => {
    document.body.innerHTML = smartSearchSectionHTML(CLIP_FILES);
    const box = /** @type {HTMLInputElement} */ (document.getElementById("ml-clip-ack"));
    expect(box.checked).toBe(false);
    expect(document.body.textContent).toContain("578 MB");
  });
});

// An import used to start the ~600 MB download without asking.
describe("_maybeStartClip when the model still has to download", () => {
  /** @type {string[]} */
  let posted;
  /** @param {boolean} answer */
  function stub(answer) {
    posted = [];
    const fetchMock = vi.fn(async (url, init) => {
      const u = String(url);
      if (u.includes("/api/v1/status")) {
        return jsonResp({ clip_installable: true, clip_ready: false, clip_extracting: false });
      }
      if (u.includes("/api/v1/clip/download-consent")) {
        if (init?.method === "POST") {
          posted.push(JSON.parse(String(init.body)).choice);
          return jsonResp({});
        }
        return jsonResp({
          needs_consent: !posted.includes("download"),
          consent: null,
          enabled: true,
          files: [
            { name: "CLIP visual encoder", size_mb: 336, host: "huggingface.co" },
            { name: "CLIP text encoder", size_mb: 242, host: "huggingface.co" },
          ],
          total_mb: 578,
        });
      }
      return jsonResp({});
    });
    vi.stubGlobal("fetch", fetchMock);
    const appConfirm = vi.fn(async () => answer);
    /** @type {any} */ (window).appConfirm = appConfirm;
    return { fetchMock, appConfirm };
  }
  afterEach(() => {
    delete (/** @type {any} */ (window).appConfirm);
  });

  const extractCalls = (/** @type {any} */ fetchMock) =>
    fetchMock.mock.calls.filter((/** @type {any[]} */ c) =>
      String(c[0]).includes("/api/v1/clip/extract")
    );

  test("asks first, showing the size, the host and what it's for", async () => {
    const { appConfirm } = stub(false);
    await _maybeStartClip();
    expect(appConfirm).toHaveBeenCalledTimes(1);
    const [title, , opts] = /** @type {any[]} */ (appConfirm.mock.calls[0]);
    expect(title).toMatch(/smart search/i);
    expect(opts.okLabel).toBe("Download (578 MB)");
    expect(opts.cancelLabel).toBe("Skip");
    expect(opts.bodyHTML).toContain("huggingface.co");
    expect(opts.bodyHTML).toContain("336 MB");
    expect(opts.bodyHTML).toMatch(/finds photos from a description/);
  });

  test("Skip starts nothing and is remembered on the server", async () => {
    const { fetchMock } = stub(false);
    const result = await _maybeStartClip();
    expect(result).toBe(false);
    expect(extractCalls(fetchMock)).toHaveLength(0);
    expect(posted).toEqual(["skip"]);
  });

  test("Esc means ask later: nothing is stored and nothing starts", async () => {
    const { fetchMock } = stub(false);
    document.body.innerHTML += '<div id="confirm-overlay"><div class="confirm-dialog"></div></div>';
    /** @type {any} */ (window).appConfirm = appConfirm;
    const result = _maybeStartClip();
    await vi.waitFor(() =>
      expect(document.getElementById("confirm-overlay")?.classList.contains("visible")).toBe(true)
    );
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    expect(await result).toBe(false);
    expect(posted).toEqual([]);
    expect(extractCalls(fetchMock)).toHaveLength(0);
  });

  test("the real Skip button (not Esc) is still remembered", async () => {
    stub(false);
    document.body.innerHTML += '<div id="confirm-overlay"><div class="confirm-dialog"></div></div>';
    /** @type {any} */ (window).appConfirm = appConfirm;
    const result = _maybeStartClip();
    await vi.waitFor(() =>
      expect(document.getElementById("confirm-overlay")?.classList.contains("visible")).toBe(true)
    );
    resolveConfirm(false);
    expect(await result).toBe(false);
    expect(posted).toEqual(["skip"]);
  });

  test("Download records the yes, then starts the extraction", async () => {
    const { fetchMock } = stub(true);
    const result = await _maybeStartClip();
    expect(result).toBe(true);
    expect(posted).toEqual(["download"]);
    await vi.waitFor(() => expect(extractCalls(fetchMock).length).toBeGreaterThan(0));
  });
});

test("returns false when CLIP unavailable", async () => {
  const fetchMock = vi.fn(async () =>
    jsonResp({ clip_available: false, clip_ready: false, clip_extracting: false })
  );
  vi.stubGlobal("fetch", fetchMock);
  const result = await _maybeStartClip();
  expect(result).toBe(false);
});

describe("the Analyze prompt", () => {
  /**
   * @param {{tick?: boolean, models?: object[], totalMb?: number}} opts
   */
  function stub(opts = {}) {
    /** @type {string[]} */
    const labels = [];
    /** @type {string[]} */
    const posted = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url, init) => {
        const u = String(url);
        if (u.includes("/api/v1/models/pending")) {
          return jsonResp({
            models: opts.models || [YUNET, ...CLIP_FILES],
            total_mb: opts.totalMb ?? 578.3,
            blocked: [],
          });
        }
        if (u.includes("/api/v1/clip/download-consent") && init?.method === "POST") {
          posted.push(JSON.parse(String(init.body)).choice);
        }
        return jsonResp({});
      })
    );
    // Render the dialog like appConfirm does, so the checkbox exists.
    const appConfirm = vi.fn((title, _sub, o) => {
      const dialog = /** @type {HTMLElement} */ (document.querySelector(".confirm-dialog"));
      dialog.innerHTML = `${o.bodyHTML}<button id="confirm-ok">${o.okLabel}</button>`;
      const okText = () => document.getElementById("confirm-ok")?.textContent || "";
      labels.push(okText());
      return new Promise((resolve) =>
        setTimeout(() => {
          if (opts.tick) {
            const box = /** @type {HTMLInputElement} */ (document.getElementById("ml-clip-ack"));
            box.checked = true;
            box.dispatchEvent(new Event("change"));
            labels.push(okText());
          }
          resolve(true);
        }, 0)
      );
    });
    /** @type {any} */ (window).appConfirm = appConfirm;
    return { posted, appConfirm, labels };
  }

  test("lists smart search apart, with its purpose, size and a skip checkbox", async () => {
    const { appConfirm } = stub();
    await analyzePreflightConsent();
    const opts = /** @type {any[]} */ (appConfirm.mock.calls[0])[2];
    expect(opts.bodyHTML).toContain("Smart search (optional)");
    expect(opts.bodyHTML).toMatch(/finds photos from a description/);
    expect(opts.bodyHTML).toContain('id="ml-clip-ack"');
    // The headline total covers the other models only.
    expect(opts.bodyHTML).toContain("(0.3 MB)");
  });

  test("ticked: the yes is recorded before analysis starts", async () => {
    const { posted } = stub({ tick: true });
    expect(await analyzePreflightConsent()).toBe(true);
    expect(posted).toEqual(["download"]);
  });

  test("left unticked: nothing is recorded (only a Skip click skips), analysis runs", async () => {
    const { posted } = stub();
    expect(await analyzePreflightConsent()).toBe(true);
    expect(posted).toEqual([]);
  });

  test("the button names the download and its size once smart search is ticked", async () => {
    const { labels } = stub({ tick: true, models: CLIP_FILES, totalMb: 578 });
    await analyzePreflightConsent();
    expect(labels).toEqual(["Analyze", "Download 578 MB & analyze"]);
  });

  test("other downloads are named with their size too", async () => {
    const { labels } = stub({ tick: true });
    await analyzePreflightConsent();
    expect(labels).toEqual(["Download 0.3 MB & analyze", "Download 578 MB & analyze"]);
  });
});

describe("the face extraction prompt", () => {
  test("doesn't offer the smart search files (they have their own prompt)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url) => {
        if (String(url).includes("/api/v1/models/pending")) {
          return jsonResp({ models: [YUNET, ...CLIP_FILES], total_mb: 578.3 });
        }
        return jsonResp({});
      })
    );
    const appConfirm = vi.fn(async () => false);
    /** @type {any} */ (window).appConfirm = appConfirm;
    await startFaceExtraction();
    const opts = /** @type {any[]} */ (appConfirm.mock.calls[0])[2];
    expect(opts.bodyHTML).toContain("YuNet face detection");
    expect(opts.bodyHTML).not.toContain("CLIP");
  });

  test("no prompt at all when only smart search is missing", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url) => {
        if (String(url).includes("/api/v1/models/pending")) {
          return jsonResp({ models: CLIP_FILES, total_mb: 578 });
        }
        return jsonResp({});
      })
    );
    const appConfirm = vi.fn(async () => false);
    /** @type {any} */ (window).appConfirm = appConfirm;
    await startFaceExtraction();
    expect(appConfirm).not.toHaveBeenCalled();
  });
});
