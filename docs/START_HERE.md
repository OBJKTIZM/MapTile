# MapTile implementation handoff

These notes record the original implementation handoff. Start with the [launch instructions](../README.md) to run MapTile today. The original pair and first 2 × 2 grid were measured at native resolution.

## Files

- PROJECT.md — product brief, workflow, image-quality rules, and output requirements.
- PLAN.md — staged implementation with concrete verification gates.
- DECISIONS.md — agreed choices, assumptions, and their consequences.

## Set up the new project

Follow the [2 × 2 capture protocol](PLAN.md#stage-0--run-the-2--2-capture-test) and place the four original PNGs and reference pair in a local `samples/` folder at the repository root.

The reference pair overlaps on the right side of the first image and the left side of the second. See the [brief](PROJECT.md#evidence-from-the-original-pair) for measured offsets and validation errors.

## Kickoff prompt

```text
Continue building MapTile in this folder.

Read PROJECT.md, PLAN.md, and DECISIONS.md, plus any repository instructions, before implementing. These briefs contain the requirements from our planning conversation. Inspect the existing folder and preserve its contents.

Use the documented 2 × 2 results as a baseline. Improve automatic placement and retry on a larger capture set, persist the project across restarts, and demonstrate a native crop read back from a tiled export. Keep seam inspection optional. The app owns placement decisions.

Choose and document a modest stack suitable for this Mac. Keep the original imagery unchanged. Make routine implementation decisions autonomously and report meaningful progress. If the grid is missing, keep its validation gate pending and use the original pair or controlled fixtures for independent checks.

The first release prepares assets for future AI analysis. Do not expand it into a classifier, 3D reconstruction system, geolocation tool, or public map service. Demonstrate working behavior and document how to launch and verify it; do not stop at another plan.
```

## What the next session should establish

- How well the app connects a larger collection unattended, including out-of-order shots, narrow overlaps, and repeated patterns.
- Whether a saved project reopens with the same layout and match evidence.
- Whether a tiled master preserves coverage, provenance, and native crop coordinates in a round-trip test.

Readability and faithful pixels matter more than a polished shell. A visually plausible join must also pass full-resolution inspection.
