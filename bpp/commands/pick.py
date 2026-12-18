"""`bpp pick` — power-user one-liner: load analysis, score, select, export.

Extracted from bpp.commands during the v0.1 cleanup. Re-exported
from `bpp.commands` for backwards compatibility with the CLI.
"""

from __future__ import annotations

import argparse
import os

from bpp.config import cfg_get
from bpp.utils.logging import get_logger


def do_pick(args: argparse.Namespace) -> int:
    """Power-user one-liner: load analysis, score, select, export."""
    import sys

    from bpp.config import DEFAULTS
    from bpp.db.connection import close_all_connections, get_db, init_db
    from bpp.db.library import get_library_dirs
    from bpp.db.photos import get_all_photos
    from bpp.plugins import load_plugins_for_cli
    from bpp.selection.choose import choose

    # ensure plugin scorers / config fields are registered
    # before we read the scoring registry.
    load_plugins_for_cli()

    log = get_logger(__name__)

    library_path = os.path.abspath(args.library)
    if not os.path.isdir(library_path):
        print(f"Error: library path does not exist: {library_path}", file=sys.stderr)
        return 1

    from bpp.db.library_layout import check_library_layout
    from bpp.errors import ValidationError

    try:
        check_library_layout(library_path)
    except ValidationError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    from bpp.utils.path_validation import split_existing_folders

    named_roots, missing = split_existing_folders(getattr(args, "source_root", None) or [])
    if missing:
        print(f"Error: --source-root folder does not exist: {', '.join(missing)}", file=sys.stderr)
        return 1
    db_path = os.path.join(get_library_dirs(library_path)["data"], "photopicker.db")
    if not os.path.exists(db_path):
        print(f"Error: no database found at {db_path}", file=sys.stderr)
        return 1

    try:
        from bpp.db.connection import backup_db

        backup_db(db_path)
        init_db(db_path)
        conn = get_db(db_path)

        # Load analyzed photos from DB
        photos = get_all_photos(conn)
        analyzed = [p for p in photos if p.get("aggregate_score") is not None]
        if not analyzed:
            print("Error: no analyzed photos found. Run analysis first.", file=sys.stderr)
            return 1

        config = dict(DEFAULTS)

        # Face boost: look up cluster IDs by name from smart_person albums
        boost_face_names = getattr(args, "boost_face", [])
        if boost_face_names:
            selected_faces = _boosted_cluster_ids(conn, boost_face_names)
            if selected_faces is None:
                return 1
            if selected_faces:
                _apply_face_boost(conn, analyzed, selected_faces, config)

        # Select top K
        selected = choose(analyzed, k=args.top, config=config)
        _print_selection(selected, args)

        # Export if --out specified and not --dry-run
        out_dir = getattr(args, "out", None)
        dry_run = getattr(args, "dry_run", False)
        if out_dir and not dry_run:
            # Folders the owner named on this command line: never one the
            # library's own rows supply.
            roots = [library_path, *named_roots]
            refused = _export(selected, analyzed, os.path.abspath(out_dir), args.quality, roots)
            if refused:
                print(
                    f"Error: {refused} photo(s) were not exported: their files are outside "
                    f"{library_path}. Name the folder they were analyzed from with "
                    "--source-root DIR.",
                    file=sys.stderr,
                )
                return 1
        elif out_dir and dry_run:
            log.info("[dry-run] Would export %d photos to %s", len(selected), out_dir)

        return 0
    finally:
        close_all_connections()


def _boosted_cluster_ids(conn, boost_face_names: list[str]) -> list[int] | None:
    """The cluster ids of the named people, or None (after printing the
    error) when a name has no smart_person album."""
    import sys

    from bpp.utils.json_utils import safe_json_loads

    # Batch-fetch all named-person albums in one IN-clause query;
    # missing names then surface in a single error message.
    placeholders = ",".join("?" for _ in boost_face_names)
    rows = conn.execute(
        f"SELECT name, rule_json FROM albums "
        f"WHERE album_type='smart_person' AND name IN ({placeholders})",
        list(boost_face_names),
    ).fetchall()
    rules_by_name = {r[0]: r[1] for r in rows}
    missing = [n for n in boost_face_names if n not in rules_by_name]
    if missing:
        print(
            f"Error: no face cluster named {', '.join(repr(n) for n in missing)}. "
            "Check named people in the web UI.",
            file=sys.stderr,
        )
        return None
    selected_faces: list[int] = []
    for name in boost_face_names:
        rule = safe_json_loads(
            rules_by_name[name], {}, context="face boost rule", expected_type=dict
        )
        cluster_id = rule.get("cluster_id")
        if cluster_id is not None:
            selected_faces.append(cluster_id)
    return selected_faces


def _apply_face_boost(conn, analyzed: list[dict], selected_faces: list[int], config: dict) -> None:
    """Raise the aggregate score of photos showing the boosted people."""
    from bpp.web.face_worker import load_face_cluster_map

    face_cluster_map = load_face_cluster_map(conn)
    face_boost = cfg_get(config, "face_selection_boost")
    selected_set = set(selected_faces)
    for item in analyzed:
        fp = item["filepath"]
        item_clusters = set(face_cluster_map.get(fp, []))
        overlap = item_clusters & selected_set
        if overlap:
            boost = face_boost * min(len(overlap), 3) / 3
            item["aggregate_score"] = min(1.0, item.get("aggregate_score", 0) + boost)


def _print_selection(selected: list[dict], args: argparse.Namespace) -> None:
    """JSON, paths only, or the human-readable table."""
    import json

    if getattr(args, "json", False):
        output = [
            {
                "filepath": s["filepath"],
                "aggregate_score": round(s.get("aggregate_score", 0), 4),
                "blur_score": round(s.get("blur_score", 0), 4),
                "exposure_score": round(s.get("exposure_score", 0), 4),
                "face_score": round(s.get("face_score", 0), 4),
                "composition_score": round(s.get("composition_score", 0), 4),
            }
            for s in selected
        ]
        print(json.dumps(output, indent=2))
    elif getattr(args, "paths_only", False):
        for s in selected:
            print(s["filepath"])
    else:
        # Human-readable table
        print(f"{'#':<4} {'Score':>7} {'Blur':>6} {'Expo':>6} {'Face':>6} {'Comp':>6}  Path")
        print("-" * 80)
        for i, s in enumerate(selected, 1):
            print(
                f"{i:<4} {s.get('aggregate_score', 0):>7.4f} "
                f"{s.get('blur_score', 0):>6.3f} "
                f"{s.get('exposure_score', 0):>6.3f} "
                f"{s.get('face_score', 0):>6.3f} "
                f"{s.get('composition_score', 0):>6.3f}  "
                f"{s['filepath']}"
            )


def _export(
    selected: list[dict],
    analyzed: list[dict],
    out_dir: str,
    quality_preset: str,
    source_roots: list[str],
) -> int:
    """Export the selection; returns how many files were refused for
    being outside ``source_roots``."""
    from bpp.output.export import export_selected
    from bpp.output.export_repeat import warn_if_repeated

    warn_if_repeated(out_dir)
    quality_map = {
        "original": ("original", None, 85),
        "high": ("jpeg", None, 92),
        "medium": ("jpeg", 2048, 85),
        "low": ("jpeg", 1024, 70),
    }
    fmt, max_size, quality = quality_map.get(quality_preset, ("original", None, 85))
    result = export_selected(
        selected,
        analysis=analyzed,
        outdir=out_dir,
        fmt=fmt,
        max_size=max_size,
        quality=quality,
        source_roots=source_roots,
    )
    get_logger(__name__).info("Exported %d photos to %s", result.exported, out_dir)
    return result.outside_source
