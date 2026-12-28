/** `read()` once it has stood still for `ms`. Writable, for a value that is settled
 *  at once (a suggestion picked, not typed). Call during component init. */
export function debounced<T>(read: () => T, ms: number, initial: T) {
	let current = $state.raw(initial);
	$effect(() => {
		const next = read();
		const timer = setTimeout(() => (current = next), ms);
		return () => clearTimeout(timer);
	});
	return {
		get current(): T {
			return current;
		},
		set current(next: T) {
			current = next;
		}
	};
}
