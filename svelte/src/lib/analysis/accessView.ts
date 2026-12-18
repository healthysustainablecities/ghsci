// Explore on an access card: the reader's own threshold, scoring, statistic and
// unit. Every figure comes from the access view endpoint (the server scores and
// weights; nothing is computed here).

export type Settled<R> = { ok: R } | { error: unknown };

/** Requests that only the latest answers: each `request` waits `delay` ms for the
 *  next (a slider drag is one request) and aborts the one before, and a response
 *  of a superseded request is dropped, so a stale figure never overwrites a newer. */
export function latestOnly<P, R>(
	fetch: (params: P, signal: AbortSignal) => Promise<R>,
	onSettled: (result: Settled<R>) => void,
	delay = 250
) {
	let timer: ReturnType<typeof setTimeout> | undefined;
	let current: AbortController | undefined;
	const cancel = () => {
		clearTimeout(timer);
		current?.abort();
		current = undefined;
	};
	return {
		request(params: P) {
			cancel();
			timer = setTimeout(() => {
				const controller = (current = new AbortController());
				fetch(params, controller.signal).then(
					(ok) => controller === current && onSettled({ ok }),
					(error) => controller === current && onSettled({ error })
				);
			}, delay);
		},
		dispose: cancel
	};
}
