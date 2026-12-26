---
name: prototype-review
description: Prototype or review a user flow, including first use, mobile layouts and difficult data. Use for UI work.
---
# Test the whole flow

Start from the user's goal, the project's DESIGN.md and a nearby working flow.
Preserve the product's type, spacing, states and interaction patterns. Flag gaps
in the reference. If competing designs are cheap to try, prototype the decisive
interaction with synthetic data. Label mocked behavior. Keep tuning controls in
the prototype and carry chosen values into the implementation.

Use the available browser tools in an isolated test environment. Give a fresh
reviewer only the role, starting URL and goal when independent review is warranted.
Without a reviewer, disclose the self-check. Avoid real accounts and external writes.

- Walk from first visit to a visible outcome and back with no setup hints.
- Check keyboard focus, reading order, contrast and touch targets at a narrow
  phone width and a desktop width. Capture affected states without personal data.
- Try loading, zero results, failure and retry. Include long names, missing
  fields and a large list. Verify that important actions stay reachable.
- For performance issues, measure the slow step with available browser timings
  under repeatable conditions before and after the change.

Report the first point of confusion, steps to reproduce, and the observed outcome
after the fix. If the browser is unavailable, mark the interaction unverified.
