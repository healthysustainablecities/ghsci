type ReadResult = {
	readonly isError: boolean;
	readonly isPending: boolean;
	readonly error: unknown;
	readonly errorUpdateCount: number;
};

/** Why a read that has nothing to show failed, or null. TanStack drops the error of
 *  such a query each time it asks again, so a message drawn from `isError` alone
 *  would come and go with every try. Call during component init. */
export function lastFailure(query: ReadResult): { readonly current: unknown } {
	let last: unknown = null;
	const failure = $derived.by(() => {
		// All four first: only the fields read are tracked.
		const { isError, isPending, error, errorUpdateCount } = query;
		if (isError) last = error;
		else if (!isPending || errorUpdateCount === 0) last = null;
		return last;
	});
	// Kept current unread: a failure first asked about during the next try is gone.
	$effect.pre(() => void failure);
	return {
		get current() {
			return failure;
		}
	};
}
