# Wearable and tracker CSVs (M2c)

Garmin has its own importer. Every other wearable or tracker comes in through one general importer, driven by a mapping file you confirm once per source (PLAN §6.3). This page walks through Google Fit. Another source works the same way.

## 1. Export

1. Open Google Takeout, click **Deselect all**, tick **Fit**, and export.
2. Unzip the download. The daily summary is a CSV in the **Daily activity metrics** folder: one row per day, a column per measurement. Ignore the JSON folders.
3. Copy that one CSV into `inbox/` in the Diagnoser data folder. Don't drop the zip: the importer reads only CSV and TSV files.

If Garmin Connect writes to Health Connect and Fit reads from it, Fit's steps and heart rate repeat Garmin's. Both values are kept; step 4 picks which one is used.

## 2. The mapping

The first time only, a source needs a mapping: which column is the date and which columns hold which metric, in which unit.

1. Run `uv run diagnoser source headers`. It prints the file's header row, scrubbed, as `inbox #1`. The Source map page shows the same row. Agents aren't cleared to run `source` on real data yet (docs/follow-ups.md), so you run it yourself, or paste the row from the page.
2. Propose a mapping for your profile and a source name of your choice (`fit` below). A mapping for Fit's daily summary looks like this; check every column name against the header row, because Google doesn't document the columns and they may differ:

   ```json
   {
     "layout": "wide",
     "date": "Date",
     "date_format": "%Y-%m-%d",
     "metrics": {
       "Step count": {"metric": "steps", "unit": "count"},
       "Distance (m)": {"metric": "distance", "unit": "m"},
       "Average weight (kg)": {"metric": "weight", "unit": "kg"},
       "Move Minutes count": {"metric": "active_min", "unit": "min"},
       "Average heart rate (bpm)": {"metric": "heart_rate_avg", "unit": "bpm"},
       "Heart Points": {"metric": "heart_points", "unit": "points", "vendor": true}
     }
   }
   ```

   Save it as `fit.json` and run `Get-Content fit.json -Raw | uv run diagnoser source propose <profile> fit --spec -` in PowerShell (`--spec` also takes the JSON inline).
   - The metrics and units the table knows are in `src/diagnoser/biometrics.py` (`METRICS`). A unit it doesn't list is refused.
   - `"vendor": true` marks a vendor's own score (Heart Points). It is kept as `fit:heart_points`, shown on the page, and never offered to `context` as a measurement.
   - Columns the mapping doesn't name (Fit's latitude and longitude columns, say) are never read.
3. Open **Source map** (under **Records & setup**). The proposal shows its first ten readings from the file in `inbox/`, in standard units, or why the file would be refused. Confirm it.

## 3. Import

Run `uv run diagnoser import`, then `uv run diagnoser rebuild`.

- A file that matches exactly one mapping is imported and moved to `imports/<profile>/fit/<date>-<hash>/`. Importing the same file again adds nothing. A later export that repeats a day replaces that day's values.
- An unreadable date, a value that isn't a number, or two rows for one day (without `"per_day"` in the mapping) refuses the whole file. It stays in `inbox/`. The terminal prints counts only; the import log in `.local/logs/` names the file and the mapping, with counts of what was wrong and never the values.
- An empty cell is no reading, never a zero.

The weekly means appear on the **Garmin** page under "Other daily measurements".

## 4. Two sources for one metric

When two sources hold the same metric, Garmin and Fit say, both values are kept, and the metric is left out of the charts and `context` until you pick a preferred source on **Source map** (Metrics from more than one source). Nothing is averaged. You can change or clear the pick at any time.

Once a metric has a pick, the other source's value is shown beside it on a day the two differ by more than they usually do. The rule is the same for every metric, so there is no gap to set:

- each day both sources report, the difference is `100 × (other − pick) / their mean`, in percent;
- the usual difference runs from the median of those days' differences minus 1.96 robust standard deviations (1.4826 × the median absolute deviation) to the median plus the same: robust Bland–Altman limits of agreement. A device that always reads a little higher moves the median, so it isn't flagged for that, and a few odd days don't widen the range enough to hide themselves;
- a day outside that range is listed under its week's mean on the **Garmin** page, with both values and the difference, and in `context` as the week's `differs`;
- with fewer than 14 days both sources reported, nothing is shown beside the pick, and the Garmin page says how many there are so far.

If one source copies the other (Fit reading Garmin's steps through Health Connect, say), most days match exactly and the usual difference is 0 % to 0 %, so any day that differs at all is listed.
