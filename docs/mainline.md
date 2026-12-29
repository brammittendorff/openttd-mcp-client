# Main line format (version 1)

A double-track line is one corridor: two lanes on adjacent tiles, with the same curves and bridges side by side.
Trains always **keep to the right**. Every line that is planned gets a file `data/mainline_<line id>.json`:

```json
{
 "version": 1, "id": 1, "drive": "right", "railtype": 0, "train_length": 4,
 "built": ["out"],
 "stations": [{"town": "A", "tile": [x, y], "axis": 0, "platforms": 2, "length": 4, "exit": 1, "depot": [x, y], "depot_dir": 0}, {"...": "B"}],
 "lanes": {"out": [[x, y, d_in, d_out, span], ...], "back": [[x, y, d_in, d_out, span], ...]},
 "slots": [{"out": [20, 27], "back": [61, 68], "dir": 1, "first": [x, y], "last": [x, y]}]
}
```

- **Directions**: 0 = NE (-x), 1 = SE (+y), 2 = SW (+x), 3 = NW (-y). Left of `d` is `(d + 3) % 4`, right is `(d + 1) % 4`.
- **lanes**: `out` runs from station A to B, `back` from B to A, both in driving order from station throat to station throat.
  One row is one piece. `d_in` is the direction in which the train enters the tile, `d_out` the one in which it leaves.
  Equal means straight track, different means a diagonal half track. With `span` > 0 the row is a bridge: it starts on `[x, y]`
  and ends `span + 1` tiles further in direction `d_in`.
- **Adjacent** means: the `back` lane lies one tile to the *left* of the `out` lane, seen in the driving direction of `out`.
  On diagonals the lanes share every second tile, each with its own half. Both halves of such a tile are ours.
  The plan's `stats.not_adjacent` counts the tiles of `back` for which this is not so (0 on most routes).
- **built**: the lanes that exist. A cheap first line may have only `out`, without signals and with one train in both directions.
  The tiles of the missing lane are reserved for it: do not build there. Do not join a line until `built` holds both lanes.
- **slots**: places for a branch. Each is 8 tiles of straight, flat, paired track of equal height, without signals.
  `out` and `back` are first and last piece index of that place in the two lanes (inclusive). `dir` is the direction of `out` there,
  `first` and `last` are the `out` tiles.
  - Right before a slot there is a signal where one fits. After a slot there is no signal for at least `train_length` + 1 tiles, in both lanes, so a
    waiting train never stands on the junction.
  - A branch that is on the right of `out` can leave `out` and join `out` without touching `back`; the same holds for `back` on its right.
    Crossing to the other lane must be done with a bridge. Whether the land beside a slot is free must be checked when the branch is planned.
- Signals of a lane are one-way path signals in the driving direction. Trains on a branch may not be longer than `train_length` tiles.
