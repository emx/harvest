---
description: "Example reference document — shows format for permanent project reference docs"
status: active
---

# [Topic] Reference

## Overview

Reference documents are permanent project documentation. They describe how things work, not what to build (that's design docs) or what happened (that's sessions/audits).

## When to Create a Reference Doc

- A system or process is stable and needs documentation
- Multiple team members (human or LLM) need to understand the same thing
- The information doesn't fit in code comments

## Format

- Frontmatter: `description` (required), `status: active`
- Clear sections with headers
- Tables for structured data
- Code blocks for examples
- Cross-references to related docs by path
