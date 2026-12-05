# Rewind demo narration

Voice: Gemini TTS `gemini-3.8-flash-tts`, voice Charon, one consistent style ("a warm, relaxed founder demoing their product to a friend"). Tags like `<breath>` are TTS cues, not spoken.

Total: 147.3 s of voice, 373 words.

## hook - The hook (0:00-0:15)
_17.6 s, 43 words, file `work/vo_hook.wav`_

Here's the thing about financial agents. They can make decisions all day long. Match payments, chase invoices, forecast cash. But when one of them gets it wrong, and eventually one will, <short pause> what stops it from making the exact same expensive mistake again tomorrow?

## intro - Introduce Rewind (0:15-0:30)
_11.7 s, 31 words, file `work/vo_intro.wav`_

That's why we built Rewind. It's self-improving memory and decision infrastructure for financial agents. When an agent messes up, Rewind fixes the damage. <breath> And then it fixes the reason it happened.

## first_decision - The first decision (0:30-1:00)
_28.0 s, 71 words, file `work/vo_first_decision.wav`_

So here's the setup. All synthetic data. Our customer, Meridian, pays sixty thousand dollars, and there are two open invoices it could match. The accounting agent pulls an old, unverified hunch out of memory, and puts the money on the wrong one. <breath> And it spreads. Collections schedules a reminder for a customer who already paid. Treasury's cash forecast is now wrong. Every agent did its job. The memory was the problem.

## learning - The learning process (1:00-1:30)
_33.1 s, 85 words, file `work/vo_learning.wav`_

Then the bank sends a signed remittance. Nope, that payment was for the other invoice. Rewind catches the contradiction by itself, and traces the real damage. Sixty thousand dollars, not the naive hundred and eighty thousand. Gemini proposes recovery plans, and each one runs in its own sandbox. Only the compensating reversal passes every check, so it's committed in one atomic transaction, history intact. <breath> Then Cognee. Rewind recalls the memory, checks it against the evidence, writes a verified lesson, and marks the old hunch superseded.

## second_decision - The second decision (1:30-2:00)
_26.9 s, 72 words, file `work/vo_second_decision.wav`_

Now the real test. Two brand new Meridian payments it's never seen. The old agent gets zero out of two. Rewind, in a fresh session, recalls the lesson from Cognee and gets two out of two. One has a verified remittance, so it's applied correctly. The other one's ambiguous, so instead of guessing, it holds the cash as unapplied and asks. <short pause> Small test, synthetic data. But that's exactly the behavior you want.

## architecture - Technical architecture (2:00-2:20)
_23.8 s, 60 words, file `work/vo_architecture.wav`_

Under the hood, these are real integrations. MongoDB Atlas is the ledger, with change streams, graph lookups, and atomic transactions. Archil gives every plan its own sandbox fork. Nimble pins the live SOFR rate and Fed holidays into each simulation. Gemini 4 Hydrogen does the reasoning. Gemini Decision 1 can only escalate to a human. And Cognee is the memory.

## close - Closing statement (2:20-2:30)
_6.4 s, 11 words, file `work/vo_close.wav`_

Financial agents shouldn't just remember. <short pause> <breath> They should get better. <short pause> That's Rewind.
