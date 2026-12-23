# Design note: disk-full forecast (no code)

Goal: for each guest/storage resource with a disk percentage, show "time to full" only when the data
justify it. Missing or noisy data shows UNKNOWN, never "never full" and never 0 days.

## Method
- Input: the per-object disk percent samples (hourly means are enough).
- Fit an ordinary least-squares line over a sliding window. Candidate windows: 7 d (default), 24 h for fast
  growth. Report the 7 d fit; use the 24 h fit only to flag acceleration (24 h slope > 2x the 7 d slope).
- Refuse a forecast (show "brak prognozy") when: fewer than 80 % of the hourly slots in the window are present;
  the window spans a gap longer than 6 h; the slope is not positive; R^2 < 0.5 (noisy or sawtooth data such
  as log rotation); current usage < 50 %.
- Time to full = (100 - current) / slope per hour, capped at "> 90 dni" display. Use the lower bound of a
  one-sided 95 % interval on the slope (slope + 1.64 x standard error) so the shown date errs early.
- Show uncertainty explicitly: "około 12 dni (przedział 8-30 dni)", never a single exact date.

## Retention and storage cost
Today per-object history is kept for at most 2 days (OPERATOR.md section 9), which is too short. Proposal: a
separate hourly rollup table `object_disk_hourly(object_id, hour, percent_avg, n)` kept 35 days. Cost:
24 x 35 = 840 rows per object; at ~100 objects ~84 k rows of three small columns, roughly 3-4 MB. Raw samples
keep their current retention. The rollup is written by the existing retention step; no new service.

## Alert semantics
The forecast is advisory (panel text on the machine detail and a "Prognoza" row), never a new alert source
in the first version. A later threshold (e.g. forecast < 7 d) needs its own incident policy and review.

## Tests to require
Synthetic linear growth, flat, sawtooth (rotation), step change (file deleted), gap handling, short history,
counter restart, and a guard test that a failed read never produces a forecast.
