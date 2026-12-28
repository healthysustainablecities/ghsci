// The admin user console's reads and actions, on the app's query layer.
import { useQueryClient, createQuery } from '@tanstack/svelte-query';
import { toast } from 'svelte-sonner';
import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
import type { UserRow } from '#lib/admin/usersTable.js';
import { api } from '#lib/api/client.js';
import type { components } from '#lib/api/schema.js';
import { pollInterval } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { problemMessage, throwApiProblem } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';

type SweepStatus = components['schemas']['UsageRefreshStatus'];

/** The whole user table in one read (the server has no q/sort/offset — see
 *  usersTable.ts). Refresh = invalidate `queryKeys.adminUsers()`. */
export function adminUsersQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.adminUsers(),
		queryFn: async () => {
			const { data, error, response } = await api.GET('/api/v1/admin/users', {});
			if (error || !data) throwApiProblem(error, response, m.admin_users_load_failed());
			// A response without the summary is treated as incomplete: one page
			// silently filtered and exported as if it were everything is worse
			// than saying so.
			return {
				rows: data.items,
				summary: data.summary ?? null,
				projectsPartial: data.projects_partial,
				truncated: data.truncated || !data.summary
			};
		}
	}));
}

/** Storage-sweep status. Polls every 2 s WHILE a sweep runs and stops by itself. */
export function sweepStatusQuery(enabled: () => boolean) {
	return createQuery(() => ({
		queryKey: queryKeys.adminSweep(),
		enabled: enabled(),
		queryFn: async (): Promise<SweepStatus | null> => {
			const { data, error, response } = await api.GET('/api/v1/admin/users/usage/refresh', {});
			if (error) throwApiProblem(error, response, m.admin_storage_progress_failed());
			return data ?? null;
		},
		refetchInterval: pollInterval<SweepStatus | null>((sweep) => (sweep?.running ? 2000 : false))
	}));
}

/** The table's refresh, and the change that ends in one. */
export function useAdminActions() {
	const queryClient = useQueryClient();
	const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.adminUsers() });
	return {
		refresh,
		/** Returns the message to show, or null on success. */
		async patchUser(userId: string, body: Record<string, string>): Promise<string | null> {
			const { error } = await withRecentMfa(() =>
				api.PATCH('/api/v1/admin/users/{user_id}', { params: { path: { user_id: userId } }, body })
			);
			if (error) return problemMessage(error, m.admin_user_update_failed());
			await refresh();
			return null;
		}
	};
}

/** Close an account. The answer is a 202: the account is ALREADY frozen — disabled,
 *  sessions revoked — and the rest runs in the background, as the operation returned. */
export async function startUserDeletion(
	user: UserRow
): Promise<{ operationId: string; error?: never } | { error: string }> {
	const { data, error } = await withRecentMfa(() =>
		api.DELETE('/api/v1/admin/users/{user_id}', {
			params: { path: { user_id: user.id } },
			body: { confirm_email: user.email }
		})
	);
	if (error || !data) return { error: problemMessage(error, m.admin_user_delete_failed()) };
	toast.success(m.admin_user_deleting({ email: user.email }));
	return { operationId: data.operation_id };
}
