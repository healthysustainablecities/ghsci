// A reusable atomic-swap controller: stale-while-revalidate for a view composed from one
// or more async sources keyed by a selection. Holds the last frame that was fully `ready`
// and swaps to the next ONLY when its target is ready too — so switching the selection
// never shows a half-updated or blank view: the previous frame stays on screen and the
// swap happens in a single paint. Source-agnostic (TanStack queries, promises, …) — the
// consumer owns the fetching.
//
// Why a controller (mirrors `MapCamera`): drive it from ONE consumer `$effect` with the
// current key, whether ALL its sources are ready, and a builder that snapshots them.
// `sync` is imperative + idempotent, so the unit is synchronously testable and the
// component owns the effect (no effect hidden inside the primitive).
import { untrack } from 'svelte';

// One type param, not two: the single call site keys frames by string, and a
// generic key bought nothing at that arity.
export class HeldFrame<F> {
	#committed = $state<{ key: string; frame: F } | null>(null);
	#target = $state<string | null>(null);

	/** Call from a consumer `$effect`. `key` identifies the selected target (null =
	 *  nothing selected); `ready` is true only when every source for `key` is loaded and
	 *  `build()` is safe to run; `build` snapshots the current sources into a frame.
	 *  Commits a new frame only when `ready` AND the key changed — otherwise keeps the
	 *  previous one. Idempotent: safe to call on every effect run.
	 *
	 *  Contract: `key` uniquely identifies a frame's content (same key ⇒ same frame). */
	sync(key: string | null, ready: boolean, build: () => F): void {
		this.#target = key;
		if (key == null || !ready) return;
		// untrack the guard read so the CALLER's $effect depends only on its own sources,
		// never on the committed state we also write here (no self-trigger).
		if (untrack(() => this.#committed)?.key === key) return;
		this.#committed = { key, frame: build() };
	}

	/** The last fully-loaded frame; `null` until the first one commits. Render this. */
	get current(): F | null {
		return this.#committed?.frame ?? null;
	}

	/** The selected target isn't on screen yet — first load OR a switch in flight. */
	get isLoading(): boolean {
		return this.#target != null && this.#committed?.key !== this.#target;
	}

	/** A newer target is loading while a previous frame is still shown → dim it. */
	get isStale(): boolean {
		return this.#target != null && this.#committed != null && this.#committed.key !== this.#target;
	}

	/** Drop the held frame on a hard context change (e.g. a project switch). */
	reset(): void {
		this.#committed = null;
		this.#target = null;
	}
}
