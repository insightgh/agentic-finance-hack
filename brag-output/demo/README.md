# Rewind demo video

`rewind-demo.mp4` is a narrated walkthrough of Rewind, the financial agent that learns how to fix itself. It runs 2:36, at 1920x1080 and 30 fps, with H.264 video and AAC audio. The poster frame is `rewind-demo.jpg`.

It shows one real run of the dashboard on synthetic data. A payment from the fictional Meridian Technologies (PAY-9001, $60,000) gets applied to the wrong invoice. Rewind detects the mistake, traces the damage, simulates three recovery plans in Archil sandboxes, commits the compensating correction in one MongoDB transaction, and writes a verified lesson to Cognee. A follow-up learning test on two unseen payments scores 0/2 for the baseline agent and 2/2 for Rewind.

## Scenes

| Time | Scene | What is on screen |
|---|---|---|
| 0:00 | The hook | Title slide with the question |
| 0:19 | Introducing Rewind | Logo slide, then the dashboard at rest |
| 0:31 | The first decision | Create incident. PAY-9001 lands on INV-1042, a collections reminder is queued and the cash forecast drops |
| 1:00 | The learning process | Signed remittance, then the live recovery (sped up 6x, labelled), the blast radius ($60,000, not the naive $180,000), Archil sandbox results, the Plans and Execution tabs, the Cognee feed entries and the Memory tab |
| 1:33 | The second decision | Run learning test: baseline 0/2, Rewind 2/2 (one correct apply, one held as unapplied) |
| 2:01 | Technical architecture | Architecture slide with each integration highlighted as it is named, then the Systems popover (6 LIVE) |
| 2:26 | Closing statement | Closing slide, then a fade out |

## Notes

- The narration was voiced with Gemini TTS (gemini-3.8-flash-tts, voice Charon). Wherever the live run is sped up, the video says so on screen. The music is a generated ambient pad mixed about 24 dB under the voice. The final mix is normalised to about -16 LUFS.
- In this run the Gemini 4 Hydrogen investigation timed out. Investigation and planning fell back to the labelled deterministic reasoner, and the three plans came from templates. An on-screen caption says this during the line "Gemini proposes recovery plans". The dashboard also shows the orange fallback label. Gemini Decision 1, Cognee, Archil, MongoDB and Nimble all reported LIVE. Nimble's data came from a stored LIVE snapshot that was taken earlier the same day.
- The dashboard went blank for about 10 s mid-recovery. That was a frontend crash in `SandboxComparison.tsx`, when `validation_results` was still undefined. That stretch was cut from the video.
- All data is synthetic. This is a hackathon prototype, not a production or compliance claim.
- To rebuild the video, run `work/assemble.py` with the video venv. Use `--check t1,t2,...` to render stills only.
