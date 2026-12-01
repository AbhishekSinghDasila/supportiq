# ADR 0002 — AI drafts are never sent without human approval

**Status:** accepted

## Context
LLMs can hallucinate or be manipulated via prompt injection embedded in tickets.
A wrong answer sent to a customer is costly (refunds, legal, trust).

## Decision
The model produces a *draft* with citations. Only an `agent` or `admin` can
approve it (optionally editing), which creates the outbound message. The model
has no tools and cannot take actions.

## Consequences
+ Prompt injection can, at worst, produce a bad draft that a human reads.
+ Approval-without-edit rate is a clean quality metric for the model.
− Still requires agent time; automation level can be raised per category later
  once metrics justify it.
