# Rewind — launch video plan (/brag-slim, tone: polished)

**What:** Rewind, the financial agent that learns how to fix itself. It catches a misapplied payment, traces the damage, rehearses competing fixes in sandboxes, applies only the one that passes every invariant, and writes a verified lesson to memory.
**Angle:** "An AI agent made a $60,000 mistake. Rewind fixed it, then made sure it can't happen again."
**Hook (0–2s):** "An AI agent put $60,000 on the wrong invoice." over the real incident line PAY-9001: INV-1042 struck, then INV-1047.
**Highlights:** $60,000 real vs $180,000 naive blast radius ($graphLookup); 3 plans in Archil sandboxes, only Plan B passes (18/18), one atomic MongoDB transaction; learning test baseline 0/2 vs Rewind 2/2.
**Punchline:** Rewind wordmark + "The financial agent that learns how to fix itself."
**Identity:** dashboard palette (canvas #F3F5F8, ink #101B2D, brand #2E4AA8, positive #13795B, negative #B42318), IBM Plex Sans / Mono, white cards with soft shadow. Visuals are real screenshots of the running dashboard (incident INC-acme-0001, synthetic data only).
**Music:** 96 BPM (beat 0.625s), soft D-major pad + muted plucks, gentle kick/shaker in the middle, soft bell on each cut. 36 beats = 22.5s, every cut on a beat.

| # | Time | Beats | Scene |
|---|------|-------|-------|
| 1 | 0.00–5.00 | 8 | Hook: headline + incident line, strike-through INV-1042 → INV-1047; "Rewind caught it from a verified bank remittance." |
| 2 | 5.00–10.00 | 8 | Blast radius: real dependency-graph panel (slow push-in) + "$60,000 actually misapplied, not the naive $180,000" |
| 3 | 10.00–15.625 | 9 | Sandboxes: real Plans & simulation table, rows reveal A/B/C, ring on Plan B (PASS 18/18); "applied in one atomic MongoDB transaction" |
| 4 | 15.625–18.75 | 5 | Learning: "Then it learns." 0/2 baseline vs 2/2 Rewind + real learning-test panel |
| 5 | 18.75–22.50 | 6 | Outro: Rewind mark, tagline, Gemini · MongoDB · Archil · Cognee |

Transitions: soft dip through the canvas color (0.3s out, 0.45s staggered rise-in). No personal data; all companies/records shown are synthetic. The dashboard's Gemini timeout/fallback notice was cropped out.
