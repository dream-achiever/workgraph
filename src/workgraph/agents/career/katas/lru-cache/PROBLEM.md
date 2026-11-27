# LRU cache

Build `LRUCache` in `solution.py`.

- `LRUCache(capacity)`: `capacity` is a positive int; anything else raises `ValueError`.
- `get(key)`: the value, or `None` when the key is missing. A hit makes the key the most recently used.
- `put(key, value)`: insert or update. Updating a key also makes it the most recently used. When the cache
  is full, evict the least recently used key first.
- `len(cache)`: how many keys are stored.
- Both `get` and `put` must be O(1). Say which data structures give you that.

Talk about: why a hash map alone is not enough, how you would make it safe for many threads, and how you
would add a time-to-live per key without slowing every call.

Run the tests: `python -m pytest -q`
