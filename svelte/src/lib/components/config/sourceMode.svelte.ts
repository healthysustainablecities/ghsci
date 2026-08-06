/** A source editor's input-method `mode`, reconciled from the draft ONLY on a definite signal
 *  (a stored file ⇒ upload; a configured provider ⇒ that fetch mode) — never snapping back on a
 *  pending/empty intermediate state (e.g. the moment you pick Upload, before a file exists). The
 *  Population and OSM source editors share this exact subtlety with different signals, so the
 *  pattern + its "don't snap back" reasoning live here once.
 *
 *  Call during component init; pass an `infer` that reads the draft and returns the definite mode,
 *  or `undefined` to leave the user's current choice untouched.
 */
export function sourceMode<M extends string>(initial: M, infer: () => M | undefined) {
	let mode = $state<M>(initial);
	$effect(() => {
		const inferred = infer();
		if (inferred) mode = inferred;
	});
	return {
		get current(): M {
			return mode;
		},
		set current(next: M) {
			mode = next;
		}
	};
}
