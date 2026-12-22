"""One-loop, file-independent pacing for the free BGE experiment.

Reservations enforce a rolling 60-second budget; spacing avoids filling that
budget in a burst. This is not a substitute for the provider's own token count.
Call acknowledge with reported usage; unknown usage retains its reservation.
"""
import asyncio
from collections import deque
import math
import time


class SmoothTokenPacer:
    def __init__(self, tpm=450000, *, clock=time.monotonic, sleep=asyncio.sleep):
        if type(tpm) is not int or not 0 < tpm < 500000:
            raise ValueError("tpm_must_be_positive_and_below_500000")
        self.tpm = tpm
        self.clock, self.sleep = clock, sleep
        self.window = deque()
        self.inflight = {}
        self.next_dispatch = 0.0
        self.cooldown_until = 0.0
        self.penalty_until = 0.0
        self.rate_reductions = 0
        self._number = 0

    def _prune(self, now):
        while self.window and self.window[0]["at"] <= now-60:
            self.window.popleft()

    def _rate(self, now):
        # A rejection lowers dispatch rate temporarily, never repeatedly to a
        # permanent 100k floor. The rolling budget remains the hard local cap.
        return self.tpm / 2 if now < self.penalty_until else self.tpm

    async def wait(self, estimated_tokens):
        if (type(estimated_tokens) not in (int, float)
                or not math.isfinite(estimated_tokens) or estimated_tokens <= 0):
            raise ValueError("positive_finite_token_reservation_required")
        tokens = math.ceil(estimated_tokens)
        if tokens > self.tpm:
            raise ValueError("single_request_exceeds_token_budget_do_not_truncate")
        # State changes before sleep contain no await, so reservations are atomic
        # for tasks on this event loop. No future slot is preallocated.
        while True:
            now = self.clock()
            self._prune(now)
            used = sum(row["tokens"] for row in self.window)
            ready = max(self.next_dispatch, self.cooldown_until)
            if used + tokens > self.tpm:
                remaining = used
                for row in self.window:
                    remaining -= row["tokens"]
                    if remaining + tokens <= self.tpm:
                        ready = max(ready, row["at"] + 60)
                        break
            if now >= ready and used + tokens <= self.tpm:
                self._number += 1
                row = {"id": self._number, "at": now, "tokens": tokens}
                self.window.append(row)
                self.inflight[row["id"]] = row
                self.next_dispatch = now + tokens * 60 / self._rate(now)
                return row["id"]
            # Recheck shared cooldown even when a previously calculated wait is
            # much longer. Cancellation happens before a reservation is made.
            await self.sleep(min(1.0, max(.001, ready-now)))

    def acknowledge(self, reservation_id, actual_tokens=None):
        if reservation_id not in self.inflight:
            raise ValueError("unknown_or_already_acknowledged_reservation")
        if actual_tokens is not None and (
                type(actual_tokens) is not int or actual_tokens < 0):
            raise ValueError("reported_token_usage_must_be_nonnegative_integer_or_unknown")
        row = self.inflight.pop(reservation_id)
        if actual_tokens is not None:
            row["tokens"] = actual_tokens
            now = self.clock()
            corrected = row["at"] + actual_tokens * 60 / self._rate(now)
            if reservation_id == self._number and not self.inflight:
                # Only a completed latest/serial request may release excess
                # spacing. Later issued reservations must never be squeezed.
                # Cooldown and rolling-window checks remain separate gates.
                self.next_dispatch = max(now, corrected)
            else:
                self.next_dispatch = max(self.next_dispatch, corrected)

    def throttled(self, retry_after=60):
        if (type(retry_after) not in (int, float)
                or not math.isfinite(retry_after) or retry_after < 0):
            raise ValueError("retry_after_must_be_nonnegative_finite_seconds")
        now = self.clock()
        if now >= self.cooldown_until:
            self.rate_reductions += 1
        self.cooldown_until = max(self.cooldown_until, now + max(60, retry_after))
        self.penalty_until = max(self.penalty_until, self.cooldown_until + 60)

    def status(self):
        now = self.clock()
        self._prune(now)
        return {"target_tpm": self.tpm, "dispatch_tpm": self._rate(now),
                "window_reserved_or_reported_tokens": sum(r["tokens"] for r in self.window),
                "inflight_reservations": len(self.inflight),
                "cooldown_seconds": max(0, self.cooldown_until-now),
                "rate_reductions": self.rate_reductions}
