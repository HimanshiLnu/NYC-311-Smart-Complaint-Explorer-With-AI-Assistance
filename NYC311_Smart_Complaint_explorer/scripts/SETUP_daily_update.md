# One-time setup for `daily_update.py`

`daily_update.py` needs the notebook's geo-enrichment logic (NTA spatial
join + major-area mapping) available as a plain script it can call, instead
of something you run by hand in Jupyter. Converting a notebook to a script
with `nbconvert` is a mechanical format change -- it copies your actual
cell code verbatim, so there's no risk of the mapping dictionaries getting
mistyped along the way (which is why this wasn't done by hand earlier).

## Step 1 -- convert the notebook

```
C:\pyenv\nyc311\Scripts\jupyter nbconvert --to script "311_data_cleaning-Copy2.ipynb" --output scripts/geo_enrich_auto
```

This produces `scripts/geo_enrich_auto.py`, containing every cell's code in
order, unchanged.

## Step 2 -- make two small edits to the generated script

Open `scripts/geo_enrich_auto.py`. It will contain the same two hardcoded
paths the notebook has (plus a couple of `print`/`get_ipython()` lines
nbconvert adds for notebook-only display calls -- safe to delete those,
they'll error outside Jupyter).

**Near the top**, find the line reading the input CSV (originally the
notebook's cell 1):
```python
df = pd.read_csv(r"...")
```
Replace it with:
```python
import sys
df = pd.read_csv(sys.argv[1])
```

**Near the bottom**, find the line saving `final_df` (originally cell 30):
```python
final_df.to_csv('...', index=False)
```
Replace it with:
```python
final_df.to_csv(sys.argv[2], index=False)
```

**Delete any line calling `get_ipython()`** (nbconvert sometimes inserts
these for notebook magics/display calls) -- they'll raise a `NameError`
outside Jupyter and aren't needed for the actual data processing.

## Step 3 -- test it once by hand

```
C:\pyenv\nyc311\Scripts\python.exe scripts\geo_enrich_auto.py scripts\cleaned_input_2026_gap.csv scripts\test_output.csv
```

If that produces `test_output.csv` with a `nyc_major_area` column
populated, it's working and `daily_update.py` can call it automatically
from here on. You won't need to touch this again unless the notebook's own
cleaning logic changes.
