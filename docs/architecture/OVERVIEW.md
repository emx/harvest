---
description: "High-level architecture overview for harvest"
status: stub
---

# Architecture Overview

## System Components

| Component | Purpose | Key Files |
|-----------|---------|-----------|
| Core | Main business logic | `src/harvest/` |

## Data Flow

Describe how data moves through the system.

## Key Decisions

| Decision | Rationale |
|----------|-----------|
| Python 3.14+ | Stable, well-supported |
| uv for packaging | Fast, reliable dependency resolution |

## Module Map

```
src/harvest/
├── __init__.py
├── config.py      # Configuration loading
└── errors.py      # Exception hierarchy
```
