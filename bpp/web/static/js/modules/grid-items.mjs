// @ts-check
/**
 * Show a list of photos in the grid: the calendar's date ranges, On This
 * Day, a tag's photos and a calendar selection all open their photos
 * this way.
 */

/**
 * Render an arbitrary list of photos into the grid via VGrid.
 *
 * @param {any[]} items
 */
export function renderGridFromItems(items) {
  const grid = document.getElementById("photo-grid");
  if (!grid) return;
  /** @type {HTMLElement | null} */
  const content = document.querySelector(".content");
  if (content) content.scrollTop = 0;
  grid.style.paddingTop = "0";
  grid.style.paddingBottom = "0";
  /** @type {any} */
  const win = window;
  if (items.length === 0) {
    // The grid's items go first: a resize redraws whatever it holds, and
    // would put the previous view's photos back over "No photos".
    if (win.vgrid) {
      win.vgrid.items = [];
      win.vgrid.totalRows = 0;
      win.vgrid.firstRow = -1;
      win.vgrid.lastRow = -1;
    }
    grid.innerHTML = '<div class="grid-empty">No photos</div>';
    return;
  }
  grid.innerHTML = "";
  win.vgrid?.setItems(items);
}
