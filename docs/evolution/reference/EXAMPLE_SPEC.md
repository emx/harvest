---
description: "Example approved specification — shows format for reference specs that CC builds against"
status: active
---

# [Component] Specification

## Purpose

Approved specs in `docs/evolution/reference/` are the source of truth for how a component works. CC reads these when implementing features. They describe the current system, not proposed changes (that's design docs).

## Format Guidelines

- Written in present tense ("The system does X", not "The system will do X")
- Include concrete examples and edge cases
- Tables for structured data (config values, API endpoints, state machines)
- Code blocks for API signatures and data formats

## When to Update

- After a design doc is implemented and verified
- When behavior changes (update spec, not just code)
- During audits that reveal spec drift
