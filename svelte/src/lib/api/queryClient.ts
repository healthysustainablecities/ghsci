import { QueryClient } from '@tanstack/svelte-query';
import { problemOf, shouldRetryQuery, statusOf } from '#lib/api/submit.js';

type PollState<T> = {
	status: string;
	error?: unknown;
	errorUpdateCount?: number;
	data?: T | undefined;
};

const FIRST_RETRY_MS = 1500;
const LONGEST_RETRY_MS = 30_000;
/** A run holding the project's database lets go when a phase ends. */
const LONGEST_WAIT_MS = 5000;

/** The 409s that pass by themselves. Any other (`precondition_failed`, a layer to
 *  compute again, no study area) stands until someone acts. */
const BUSY = new Set([
	'pipeline_running',
	'conflict',
	'db_locked',
	'db_connection_closed',
	'project_db_busy'
]);

/** A run holds the project's database, or is replacing the data: a wait, not a failure. */
export function isHeldByRun(error: unknown): boolean {
	return statusOf(error) === 409 && BUSY.has(problemOf(error)?.code ?? '');
}

/** When a failed read is asked again, after `failures` in a row: 1.5 s, doubling,
 *  up to 30 s; never, for an answer that asking again will not change. */
function recoveryDelay(error: unknown, failures: number): number | false {
	const held = isHeldByRun(error);
	const status = statusOf(error);
	if (!held && status !== undefined && status >= 400 && status < 500) return false;
	return Math.min(FIRST_RETRY_MS * 2 ** (failures - 1), held ? LONGEST_WAIT_MS : LONGEST_RETRY_MS);
}

/** A query's count of errors at its last answer. TanStack never resets that count,
 *  so the failures in a row are what it has gained since. */
const errorsAtAnswer = new WeakMap<object, number>();

/** The `refetchInterval` of every read: a failed one is asked again until it answers,
 *  and one that answers keeps its own cadence (`whileWell`; none by default). */
export function pollInterval<T = unknown>(
	whileWell: (data: T | undefined) => number | false = () => false
) {
	return (query: { state: PollState<T> }): number | false => {
		const { status, error, errorUpdateCount = 0, data } = query.state;
		if (status === 'success') errorsAtAnswer.set(query, errorUpdateCount);
		if (status !== 'error') return whileWell(data);
		return recoveryDelay(error, Math.max(1, errorUpdateCount - (errorsAtAnswer.get(query) ?? 0)));
	};
}

/** The app's one query client: its defaults are the rules every read follows. */
export function createAppQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: {
			queries: {
				staleTime: 30_000,
				gcTime: 5 * 60_000,
				refetchOnWindowFocus: false,
				retry: shouldRetryQuery,
				refetchInterval: pollInterval()
			}
		}
	});
}

/** Ask again, now, for every read on the page that failed. Not one being asked already,
 *  nor one that only a person asks again (`refetchInterval: false`). */
export function refetchFailedReads(queryClient: QueryClient): Promise<void> {
	return queryClient.refetchQueries({
		type: 'active',
		predicate: ({ state, observers }) =>
			state.status === 'error' &&
			state.fetchStatus === 'idle' &&
			observers.some(({ options }) => options.refetchInterval !== false)
	});
}
