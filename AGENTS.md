# Project agent instructions

## Chat moderation labeling

Before reviewing, classifying, or bulk-labeling chat data, read
`reports/manual_moderation_policy_2026-09-12.md` in full and use it as the
authoritative project policy.

- Apply the policy by meaning and target, not by keyword matching alone.
- Preserve the four-way review distinction: `normal`, `caution`, `hold`, and
  `block`. Only confirmed binary labels belong in model training data.
- Treat an actual broadcaster/operator `kick` or `mute` as a strong block
  signal. Link only the same user's last meaningful chat; if there is no linked
  chat, preserve the event without inventing a training sentence.
- For a surface-neutral or unresolved abbreviation linked to an operator
  action, retain the block label under `operator_context` without turning the
  phrase itself into a global banned keyword.
- When the user confirms a new boundary, add it to the policy with: the target,
  the reason, a confirmed example, and a nearby allowed counterexample when
  useful. This is required so later labeling sessions reproduce the decision.
- Ask the user only about genuinely unresolved meanings or boundaries. Apply
  already-confirmed policy without asking again.
- Back up the SQLite database before material bulk-label changes, preserve
  existing unrelated labels, and verify changed counts afterward.

## Per-streamer chat moderation

The automatic chat-management system runs separately for each streamer, and
separately from the LCK chat filter above.

- Each streamer has one policy file: `reports/channel_policies/<SOOP id>.md`
  (for example `phonics1.md` for 김민교). Read `reports/channel_policies/README.md`
  and that streamer's file in full before labeling or evaluating that channel's chat.
- Do not apply the LCK policy to a streamer's channel or the channel policy to
  LCK chat, and do not mix their labels or training data.
- Confirmed channel boundaries go into that streamer's file, with the same
  target / reason / example / counterexample format.
