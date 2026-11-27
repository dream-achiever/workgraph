# Parking lot

Build a parking lot in `solution.py`. `Size`, `Vehicle` and `Spot` are given; do not change their fields.

- A vehicle fits a spot whose size is the same or larger (`SMALL < MEDIUM < LARGE`).
- `ParkingLot(spots, strategy=None)`: spot ids are unique (a duplicate raises `ValueError`). Without a
  strategy, use `FirstFit`.
- `park(vehicle) -> Spot`: put the vehicle in the spot the strategy picks. A plate already parked raises
  `ValueError`; no spot that fits raises `LotFull`.
- `leave(plate) -> Spot`: free its spot and return it; an unknown plate raises `KeyError`.
- `available(size=None) -> int`: free spots of exactly `size`, or all free spots.
- `where(plate) -> Spot | None`.
- Strategies implement `SpotStrategy.choose(free_spots, vehicle) -> Spot | None` and get only free spots:
  - `FirstFit`: the first fitting spot in the order the lot was given.
  - `BestFit`: the smallest fitting spot (ties: the earliest given).
  Adding a third strategy must not need an edit to `ParkingLot`.

Talk about: floors and gates, payment and tickets, two cars racing for the last spot, and what you would
store to rebuild the state after a restart.

Run the tests: `python -m pytest -q`
