"""WebAppState collaborator: analysis-related background state.

Originally ``WebAppState`` carried five attributes related to the phash
compute + thumbnail warm lifecycle as bare fields:

* ``phash_ready`` — a ``threading.Event`` flipped True once the phash
  compute thread has populated phashes for every analysed photo.
* ``_phash_generation`` — monotonic counter bumped by
  ``switch_library`` so an orphan compute thread from the old library
  refuses to ``set()`` the new library's Event.
* ``_compute_thread`` / ``_warm_thread`` — handles for the two daemon
  threads (phash compute + thumbnail cache warm). Tracked so
  ``switch_library`` can join them before swapping the DB underneath.
* ``_cancel_warm`` — ``threading.Event`` the warmer polls between
  iterations so library switch / shutdown can drain it cleanly.

Five interrelated fields, one logical concern: "the in-flight
analysis-derived background work for this library." They are grouped
under ``AnalysisStore`` so a future maintainer doesn't have to
piece the relationship back together from cross-file reads.

This module defines :class:`AnalysisStore`. WebAppState constructs one
at start; property delegates preserve the legacy bare-attribute access
so the existing call sites continue to work unchanged.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from bpp.utils.logging import get_logger

log = get_logger(__name__)


@dataclass
class AnalysisStore:
    """Bundle of analysis-derived background state owned by one WebAppState.

    Field semantics are inherited from the original ``WebAppState``
    fields; see the module docstring for the full story. The generation counter is the
    load-bearing invariant: switch_library increments it; threads
    spawned for library A check it against their captured generation
    before signaling Events, so an orphaned thread from a switched-
    away library can't write into the new library's state.
    """

    #: Set ``True`` when the phash compute thread has populated phashes
    #: for every analysed photo. Replaced (new Event) on library switch.
    phash_ready: threading.Event = field(default_factory=threading.Event)

    #: Monotonic counter. ``switch_library`` bumps it; spawning threads
    #: capture it at spawn time and refuse to fire Event sets if the
    #: current generation has moved on.
    phash_generation: int = 0

    #: Thread handles. Tracked (not fire-and-forget) so
    #: ``switch_library`` / ``shutdown`` can join them before the DB
    #: pool is closed.
    compute_thread: threading.Thread | None = None
    warm_thread: threading.Thread | None = None

    #: Cancel signal the thumbnail warmer polls between iterations.
    #: Independent of the workers' cancel tokens because the warmer is
    #: a daemon helper, not a registered BackgroundWorker.
    cancel_warm: threading.Event = field(default_factory=threading.Event)

    #: Cancel signal + live progress for the phash backfill compute
    #: thread. The backfill is a CPU-heavy startup pass (decode + hash
    #: every not-yet-hashed photo) that, on a large real library, must
    #: be (a) cancellable on switch/shutdown so it doesn't keep churning
    #: and (b) visible — it pegged a machine + ran silently before this.
    #: ``phash_running``/``phash_done``/``phash_total`` are surfaced via
    #: /api/v1/status.
    phash_cancel: threading.Event = field(default_factory=threading.Event)
    phash_running: bool = False
    phash_done: int = 0
    phash_total: int = 0
    #: Live progress of the one-time date check (schema v45, phase 5b),
    #: surfaced via /api/v1/status like the phash backfill.
    date_check_running: bool = False
    date_check_done: int = 0
    date_check_total: int = 0

    #: Re-entrancy queue for the derived-recovery pipeline: when an
    #: analyze finishes while a recovery thread is still running, its
    #: data is parked here and the running thread re-spawns with it at
    #: the end instead of two threads racing the same rows.
    recovery_rerun: list[Any] | None = None
    #: The last derived-recovery run (hash backfill + dup clusters +
    #: smart albums) died: shown by /api/v1/health, like phase5_failed.
    #: Reset when a run starts.
    recovery_failed: bool = False
    #: The derived-recovery pipeline is running (all of it, not just the
    #: hash phase): /api/v1/health ``derived_recovery.in_flight``.
    recovery_running: bool = False
    #: Resuming an interrupted face extraction runs on its own thread at
    #: startup (it can take minutes on a large library, and used to block
    #: startup and every library switch); /api/v1/health ``face_recovery``.
    face_recovery_thread: threading.Thread | None = None
    face_recovery_running: bool = False
    face_recovery_failed: bool = False
    face_recovery_cancel: threading.Event = field(default_factory=threading.Event)
    #: The phase-5 backfill (dup clusters + smart albums after startup):
    #: joined with the other per-library threads on a switch, so it can't
    #: write while the pool closes.
    phase5_thread: threading.Thread | None = None
    #: The last missing-file scan refused to mark more than half the
    #: library missing: ``(missing, total)``; /api/v1/health shows it so a
    #: real mass deletion isn't mistaken for a healthy library.
    missing_scan_refused: tuple[int, int] | None = None

    def bump_generation_and_reset_phash(self) -> None:
        """Atomically: increment the generation counter and install a
        fresh ``phash_ready`` Event.

        Called by ``switch_library`` so orphan compute threads from the
        old library refuse to signal the new library's Event.
        """
        # Order matters: replace the Event FIRST so any thread that
        # captured `phash_ready` before the bump sees the OLD Event;
        # the generation guard then prevents it from setting the new
        # one. Reversing the order would leave a tiny window where a
        # late writer could set the NEW Event under the OLD generation.
        self.phash_ready = threading.Event()
        self.phash_generation += 1
        # Fresh cancel token + reset progress for the new library so an
        # orphaned backfill can't leave the new lib showing stale "running".
        self.phash_cancel = threading.Event()
        self.phash_running = False
        self.phash_done = 0
        self.phash_total = 0
        self.date_check_running = False
        self.date_check_done = 0
        self.date_check_total = 0
        # A failure in the old library says nothing about the new one.
        self.recovery_failed = False
        self.recovery_running = False
        self.face_recovery_cancel = threading.Event()
        self.face_recovery_running = False
        self.face_recovery_failed = False
        # A thread the drain could not join belongs to the old library:
        # disowned here, so its ownership checks (face recovery's flag,
        # the hash backfill's generation) fail and the new library's
        # state stays its own. The thread holds its captured cancel token.
        self.warm_thread = None
        self.compute_thread = None
        self.face_recovery_thread = None
        self.phase5_thread = None
        self.missing_scan_refused = None

    def rearm_phash(self) -> None:
        """After the open library was cleared: a fresh cancel token and
        progress for the same library. The generation stays, so the
        health thread's callbacks (bound to it at startup) keep
        reporting; a bump here made every later refused scan vanish."""
        self.phash_cancel = threading.Event()
        self.phash_running = False
        self.phash_done = 0
        self.phash_total = 0
        self.date_check_running = False
        self.date_check_done = 0
        self.date_check_total = 0
        self.recovery_failed = False

    def _threads(self) -> list[tuple[str, threading.Thread | None]]:
        return [
            ("warm_thread", self.warm_thread),
            ("compute_thread", self.compute_thread),
            ("face_recovery_thread", self.face_recovery_thread),
            ("phase5_thread", self.phase5_thread),
        ]

    def threads_alive(self) -> list[str]:
        """Names of the background threads still running."""
        return [name for name, t in self._threads() if t is not None and t.is_alive()]

    def join_threads(self, timeout: float) -> None:
        """Signal cancel + join both daemon threads.

        ``switch_library`` calls this before swapping the DB connection
        pool so the threads release any open conns first. Best-effort:
        a thread that won't join within ``timeout`` triggers an ERROR
        log but doesn't block the caller.
        """
        self.cancel_warm.set()
        # Signal the phash backfill to stop at its next loop check so it
        # doesn't keep decoding images while we tear down the DB pool.
        self.phash_cancel.set()
        self.face_recovery_cancel.set()
        # One deadline for all of them: a caller waiting on a 30 s
        # request budget must not wait 30 s per thread.
        deadline = time.monotonic() + timeout
        for name, t in self._threads():
            if t is not None and t.is_alive():
                t.join(timeout=max(0.0, deadline - time.monotonic()))
                if t.is_alive():
                    log.error(
                        "%s did not stop within %ds — DB connections may race on shutdown",
                        name,
                        timeout,
                    )
        # Clear the handles that stopped, so a stale one doesn't survive
        # into the next library lifetime; a thread still running stays
        # known (threads_alive reports it, the next join waits for it).
        for name, t in self._threads():
            if t is not None and not t.is_alive():
                setattr(self, name, None)
