// @ts-check
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { renderGridFromItems } from "../bpp/web/static/js/modules/grid-items.mjs";

beforeEach(() => {
  document.body.innerHTML = '<div class="content"><div id="photo-grid"></div></div>';
});

afterEach(() => {
  document.body.innerHTML = "";
  delete (/** @type {any} */ (window).vgrid);
});

describe("renderGridFromItems", () => {
  test("renders empty state when items is empty", () => {
    renderGridFromItems([]);
    expect(document.getElementById("photo-grid")?.innerHTML).toContain("No photos");
  });

  test("an empty list also empties the grid, so a resize can't redraw the last view", () => {
    const vgrid = { items: [{ id: 1 }], totalRows: 1, firstRow: 0, lastRow: 0, setItems: vi.fn() };
    /** @type {any} */ (window).vgrid = vgrid;
    renderGridFromItems([]);
    expect(vgrid.items).toEqual([]);
    expect([vgrid.totalRows, vgrid.firstRow, vgrid.lastRow]).toEqual([0, -1, -1]);
  });

  test("calls vgrid.setItems for non-empty input", () => {
    const setItems = vi.fn();
    /** @type {any} */ (window).vgrid = { setItems };
    renderGridFromItems([{ id: 1 }, { id: 2 }]);
    expect(setItems).toHaveBeenCalledWith([{ id: 1 }, { id: 2 }]);
  });

  test("no-op when #photo-grid is missing", () => {
    document.body.innerHTML = "";
    expect(() => renderGridFromItems([])).not.toThrow();
  });
});
