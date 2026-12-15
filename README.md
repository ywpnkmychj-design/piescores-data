# piescores-data

Daily NFL data for [Pie Scores](https://piescores.com).

A scheduled GitHub Action runs `update.py` twice a day. It downloads the free
[nflverse](https://github.com/nflverse) data, converts every finished game of the
current season into the box-score format the Pie Scores WordPress plugin reads, and
saves it under `games/` with an index in `manifest.json`.
The plugin checks `manifest.json` every hour and imports any games it doesn't have yet.

To run it by hand: **Actions** tab → **Update NFL data** → **Run workflow**.

Data: nflverse (CC-BY 4.0) and NFL.com headshots via nflverse.
