// The admin user console's data flow, on the SAME query layer as the rest of
// the app. Until this file the admin surface was the one place that bypassed
// TanStack — a hand-rolled load() + a bare setInterval sweep poll — which
// meant two competing data-flow idioms with no documented rule (2026-08-31
// review, finding 11). Reads are query factories keyed in `queryKeys`;
// actions run through one helper that maps RFC 9457 problems and invalidates
// the users key, so every mutation refreshes the table the same way.
import { useQueryClient, createQuery } from '@tanstack/svelte-query';
import { browser } from '$app/env';
import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
import type { UserRow, UserSummary } from '#lib/admin/usersTable.js';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { problemMessage, throwApiProblem } from '#lib/api/submit.js';

export interface UsersSnapshot {
	rows: UserRow[];
	summary: UserSummary | null;
	projectsPartial: boolean;
	truncated: boolean;
}

export interface SweepStatus {
	running: boolean;
	accounts_done: number;
	accounts_total: number;
	error: string | null;
}

/** The whole user table in one read (the server has no q/sort/offset — see
 *  usersTable.ts). Refresh = invalidate `queryKeys.adminUsers()`. */
export function adminUsersQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.adminUsers(),
		enabled: browser,
		queryFn: async (): Promise<UsersSnapshot> => {
			const { data, error, response } = await api.GET('/api/v1/admin/users', {});
			if (error || !data) {
				throwApiProblem(error, response, 'Could not load users.');
			}
			// Deploy-skew guard, deliberately BEYOND the generated type: assets
			// outlive a deploy, so a new bundle can face an old server whose
			// response still pages (next_cursor) or omits the summary. One page
			// silently filtered and exported as if it were everything is worse
			// than saying so — pinned by the panel's "still pages" test.
			const skew = data as typeof data & { next_cursor?: string | null };
			return {
				rows: data.items,
				summary: data.summary ?? null,
				projectsPartial: data.projects_partial ?? false,
				truncated: (data.truncated ?? false) || Boolean(skew.next_cursor) || !data.summary
			};
		}
	}));
}

/** Storage-sweep status. Polls every 2 s WHILE a sweep runs and stops itself
 *  on terminal — the refetchInterval callback returning `false` is the
 *  query-layer replacement for the old bare `setInterval` + clearInterval. */
export function sweepStatusQuery(enabled: () => boolean) {
	return createQuery(() => ({
		queryKey: queryKeys.adminSweep(),
		enabled: browser && enabled(),
		queryFn: async (): Promise<SweepStatus | null> => {
			const { data, error, response } = await api.GET('/api/v1/admin/users/usage/refresh', {});
			if (error) throwApiProblem(error, response, 'Could not read storage measurement progress.');
			return (data as SweepStatus | undefined) ?? null;
		},
		refetchInterval: (query) => (query.state.data?.running ? 2000 : false)
	}));
}

/** One shape for every admin mutation: recent-MFA wrap, RFC 9457 message
 *  mapping, users-key invalidation. Returns the error message or null. */
export function useAdminActions() {
	const queryClient = useQueryClient();

	async function run(
		action: () => Promise<{ error?: unknown }>,
		fallback: string
	): Promise<string | null> {
		const { error } = await withRecentMfa(action);
		if (error) return problemMessage(error, fallback);
		await queryClient.invalidateQueries({ queryKey: queryKeys.adminUsers() });
		return null;
	}

	return {
		run,
		refresh: () => queryClient.invalidateQueries({ queryKey: queryKeys.adminUsers() }),
		patchUser: (userId: string, body: Record<string, string>, fallback: string) =>
			run(
				() =>
					api.PATCH('/api/v1/admin/users/{user_id}', {
						params: { path: { user_id: userId } },
						body
					}),
				fallback
			)
	};
}
