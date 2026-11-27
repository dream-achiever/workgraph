# Rate limiter

Build two rate limiters in `solution.py` that share one interface, `RateLimiter.allow(key) -> bool`.
Limits are per key (for example per user or per API token): one key running out never blocks another.

- `TokenBucket(capacity, refill_per_sec, clock=time.monotonic)`: each key starts with a full bucket of
  `capacity` tokens; each allowed call takes one token; tokens refill continuously at `refill_per_sec`
  and never above `capacity`.
- `SlidingWindow(limit, window_sec, clock=time.monotonic)`: at most `limit` allowed calls per key in any
  window of `window_sec` seconds ending now (a sliding log or a sliding counter, your choice; say which).
- `clock` returns seconds as a float. Tests pass a fake clock; never call `time` directly.
- Bad settings (capacity, limit or window <= 0, negative refill) raise `ValueError`.
- Many threads call `allow` at once: no call may be allowed twice for the same token.

Talk about: memory per key and how to expire idle keys, the burst each algorithm lets through, and how
you would move this to many servers (a shared store, atomic scripts, clock skew).

Run the tests: `python -m pytest -q`
