# Larger stations

`trainbot/stations.py` rebuilds a running station in stages. It is used by `play` through `options.py`.

## Shape

- Trains enter over the arriving lane, drive through the platform and leave at the far end. A return track around the station leads back
  to the departing lane. Arriving and departing trains never use the same track. Dead-end platforms (`ends`) are the fallback where the
  return track does not fit.
- The return track joins one tile before the straight track in front of the depot. Joining later asks for a turn of 90 degrees, and
  every train with a service order for that depot gets lost.
- A rebuilt loading station gets a second depot beside the arriving lane, for new trains. From the first depot they would make a whole empty
  trip first, because the way out over the arriving lane is closed. Service orders keep using the first depot.
- Signals stand two tiles apart near the station, except where a waiting train would stand on a junction.
- Platforms are as long as the longest train the server allows.

## Rebuilding

Order: land, platforms, way out, platform ends, links, way in, entry depot, old way out, close signals. The old way out closes only when
the line and both depots can be reached from every platform, in a moment without a train that needs it. The plan and its price are written to
`data/stations.json` first; `finish()` goes on after an interruption. Nothing starts when the price does not fit above the reserve.
Trains that still wait in the first depot when the old way closes make one empty trip and are shown as lost meanwhile.

## Measurements

Flat test world, 110 tiles, engine of 112 km/h and 1000 hp, no breakdowns, no cargo, more trains than the line can take, 200 days,
one or two runs each. Tonnes are trains times the room of their coal hoppers (30 t each), so an upper limit.

| Station | 3-tile trains a month | 5 tiles | 7 tiles | Tonnes a month, 3 / 5 / 7 tiles |
|---|---|---|---|---|
| Two platforms, one throat | 5.6 | - | 2.7 (1.6 when jammed) | 840 / - / 1050 |
| Separate way in and out, signals far apart | 5.6 | - | - | 840 / - / - |
| The same with signals every 2 tiles | 7.5 | 6.1 | 5.0 | 1130 / 1650 / 1950 |
| The same with 4 platforms | 7.1 | 5.9 | 4.8 | 1070 / 1590 / 1870 |

- With a queue, the limit is how fast trains pull away one after another, not the number of platforms.
- Four platforms share one exit. When more trains are ready than can leave, the one that asks first after the track is free goes, not the
  one that waited longest: single trains stood 50 to 90 days, but every one left in the end. With 16 instead of 24 trains (6.8 a month)
  none stood longer than a day. Because more platforms do not raise the flow either, only two are offered (`OFFERED`).
- Signals close together do little for the old station (5.8), a second engine gives 6.1 instead of 5.6.
- With breakdowns, spacing trains out in the depot gave 4.7 instead of 4.4 a month and hardly any waiting.
- The way through is longer. On a real line with three trains and no queue it cost about a tenth of the income, so a
  station is only rebuilt when it is nearly full.

A coal field of 672 t a month at 75% rating needs about 3.4 trains a month of 3 tiles or 1.3 of 7 tiles.
