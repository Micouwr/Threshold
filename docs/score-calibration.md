# Score calibration

Status: planned. Runs after the three-case evaluation is recorded, and only when Gemini generate is healthy.

## The problem

The match score has no rubric and no score bands behind it, and the gate has never been tested near 80. The default of 80 is an uncalibrated judgment default, not a measured cutoff.

## Method

1. Ryan judges about 20 real postings as fits or not fits, from his own bar.
2. The scorer runs over all 20 with the current prompt, unchanged.
3. Check where the scores actually separate fits from not fits.
4. Re-score a few postings twice to measure how much a score moves between runs.

## Cost

About 20 generate requests plus a few repeats, most of a day of the 20 per day free-tier quota. No other work that spends quota runs that day.

## What it decides

Whether 80 separates fits from not fits, and whether the verdict (STRONG, MODERATE, WEAK) should be tied to score bands. No prompt change and no number change happens before this data exists.
