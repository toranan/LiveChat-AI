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
