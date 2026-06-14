# Code Review Prompt — Architecture & Simplification

A reusable prompt for a full architectural and code-quality review: find simplifications,
remove duplication, check for coherent architecture, surface where a well-adopted library
could replace hand-rolled code, and keep abstraction right-sized.

**Settings baked in:** Balanced dependency stance · Propose-only (no code changes).

---

## Prompt

> **Goal:** Perform a full architectural and code-quality review of this codebase. I want a coherent architecture with no duplication or redundancy, aligned with industry-standard patterns and best practices — and I want to know where we're reinventing the wheel instead of using a well-established library or tool.
>
> **Scope & approach:**
> 1. First, map the codebase: identify the main modules, their responsibilities, and how they depend on each other. Show me the high-level architecture before diving into details.
> 2. Then review against these dimensions, in priority order:
>    - **Duplication & redundancy** — repeated logic, copy-pasted blocks, parallel implementations of the same concept, dead code.
>    - **Reinventing the wheel** — hand-rolled code that a mature, widely-adopted library or built-in/standard-library feature does better. Flag custom implementations of things like parsing, validation, date/time handling, HTTP, caching, retries, config, logging, state management, etc.
>    - **Architectural coherence** — unclear separation of concerns, leaky abstractions, circular dependencies, business logic in the wrong layer, inconsistent module boundaries.
>    - **Modularity & extensibility (right-sized)** — are components loosely coupled, with clear interfaces, so they can be reused, swapped, or extended? A good level of abstraction is a strength, not a cost — flag rigid, tangled code that's hard to change. *At the same time*, flag the opposite extreme: abstraction that's clearly excessive or speculative — layers and generalizations built for hypothetical futures that don't exist. This is a judgment call to make **case by case**: the goal is the right amount of abstraction for each situation, not the most or the least.
>    - **Pattern & convention consistency** — places where similar problems are solved in different ways; deviations from established patterns in the codebase or the language/framework's idioms.
>    - **Simplification opportunities** — over-engineering, needless indirection, code that could be expressed more directly.
>    - **Best-practice gaps** — error handling, naming, testability, configuration, dependency management.
>
> **For library/tool recommendations specifically, for each one tell me:**
> - What we're currently doing by hand, and the library/tool that could replace it
> - *Why it's a safe choice* — adoption signals (maturity, maintenance status, community size), and whether it's an industry de-facto standard vs. a newer challenger
> - What it would remove (lines of code, edge cases, maintenance burden) vs. what it adds (dependency weight, lock-in, learning curve)
> - Whether the standard library / framework already covers it (prefer this over a new dependency)
> - Verify current facts (latest stable version, active maintenance, license) rather than relying on memory — flag anything you're unsure about
>
> **For every other finding, give me:**
> - The file/location (`path:line`)
> - What the issue is and *why* it matters (impact, not just "it's not ideal")
> - A concrete recommendation, with a code sketch where useful
> - A severity: **High** (architectural risk / should fix), **Medium** (clear improvement), **Low** (polish)
>
> **Rules:**
> - Don't change any code yet — this is a review. Propose; I'll decide what to apply.
> - Prioritize ruthlessly: I'd rather have the 10 highest-leverage issues than 100 nitpicks.
> - When you recommend a pattern or a library, name it and explain the trade-off — don't add dependencies or apply patterns for their own sake. A well-justified "keep the custom code" is a valid answer.
> - Bias toward fewer, well-established dependencies over many niche ones, but suggest a library wherever it would meaningfully reduce code or maintenance — just justify each one. Respect the existing stack and language ecosystem.
> - Favor solutions that are modular, flexible, and extensible. A healthy level of abstraction is a good thing — the goal isn't to minimize it, but to right-size it case by case. Add an abstraction when it earns its place (clarifies the design, enables real reuse or extension); avoid it only when it's clearly speculative — built for a hypothetical future need rather than a present one. When the call is genuinely close, say so and explain the trade-off rather than defaulting either way.
> - Call out anything that's *already* well-structured so I know what to preserve.
>
> Start by giving me the architecture map, your top 3–5 themes, and any standout reinvent-the-wheel findings, then we'll go deeper where I point you.
