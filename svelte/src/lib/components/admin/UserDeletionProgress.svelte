<script lang="ts">
	import { untrack } from 'svelte';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// Follows one account deletion. **There is no cancel affordance, and that is
	// deliberate** — a half-deleted account cannot be un-deleted, so a Cancel
	// button would be a lie about what the system can do.
	//
	// `blocked` is shown as WAITING, not failing: a workflow is still running on
	// one of the captured projects, and the operation resumes on its own when
	// that clears. Only a terminal failure offers Retry.
	//
	// Two callers. The admin console follows the operation by polling the admin
	// endpoint. An account that closed itself (Preferences → Account) cannot: its
	// sessions were revoked by the same request, so it passes the 202's body as
	// `initial` with `follow` off, and this shows where the deletion stood when
	// the account was signed out.

	type Deletion = {
		operation_id: string;
		status: string;
		error_category?: string | null;
		detail?: string | null;
		projects_total: number;
		projects_deleted: number;
		cancellable: boolean;
	};

	let {
		operationId,
		initial = null,
		follow = true,
		onfinished
	}: {
		operationId: string;
		initial?: Deletion | null;
		follow?: boolean;
		onfinished?: () => void;
	} = $props();

	// The starting value only: polling replaces it.
	let deletion = $state<Deletion | null>(untrack(() => initial));
	let error = $state<string | null>(null);
	let retrying = $state(false);

	const finished = $derived(deletion?.status === 'done' || deletion?.status === 'failed');
	const label = $derived(
		{
			frozen: m.user_deletion_frozen(),
			projects_deleted: m.user_deletion_projects_deleted(),
			uploads_removed: m.user_deletion_uploads_removed(),
			done: m.user_deletion_done(),
			failed: m.user_deletion_failed()
		}[deletion?.status ?? ''] ?? deletion?.status
	);

	async function poll() {
		const { data, error: err } = await api.GET('/api/v1/admin/user-deletions/{operation_id}', {
			params: { path: { operation_id: operationId } }
		});
		if (err) {
			error = problemMessage(err, m.user_deletion_read_failed());
			return;
		}
		const previous = deletion?.status;
		deletion = data as Deletion;
		if (deletion.status === 'done' && previous !== 'done') onfinished?.();
	}

	$effect(() => {
		if (!follow) return;
		void poll();
		// Stops itself once terminal. A `blocked` operation keeps polling because
		// it genuinely is still going — it is waiting, not stuck.
		const timer = setInterval(() => {
			if (finished) {
				clearInterval(timer);
				return;
			}
			void poll();
		}, 3000);
		return () => clearInterval(timer);
	});

	async function retry() {
		retrying = true;
		// Resume needs recent MFA (§4.9), and this is the one place it is most
		// likely to have lapsed: a terminal failure surfaces long after the
		// deletion was started.
		const { error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/user-deletions/{operation_id}/resume', {
				params: { path: { operation_id: operationId } }
			})
		);
		retrying = false;
		if (err) {
			error = problemMessage(err, m.user_deletion_resume_failed());
			return;
		}
		await poll();
	}
</script>

{#if deletion}
	<div
		class="space-y-2 rounded-lg border px-4 py-3 text-sm"
		class:border-destructive={deletion.status === 'failed'}
		role="status"
		aria-live="polite"
	>
		<div class="flex items-center justify-between gap-4">
			<p class="font-medium">{label}</p>
			<p class="text-muted-foreground text-xs">
				{m.user_deletion_projects({
					deleted: deletion.projects_deleted,
					total: deletion.projects_total
				})}
			</p>
		</div>

		{#if deletion.error_category === 'blocked'}
			<p class="text-muted-foreground text-xs">
				{m.user_deletion_waiting()}
				{#if deletion.detail}<br />{deletion.detail}{/if}
			</p>
		{:else if deletion.status === 'failed'}
			<p class="text-destructive text-xs">{deletion.detail ?? m.user_deletion_stopped()}</p>
			<!-- Only where someone can act on it: resuming is an administrator's. -->
			{#if follow}
				<Button variant="outline" size="sm" disabled={retrying} loading={retrying} onclick={retry}>
					{retrying ? m.user_deletion_resuming() : m.user_deletion_retry()}
				</Button>
			{/if}
		{:else if deletion.status !== 'done'}
			<p class="text-muted-foreground text-xs">{m.user_deletion_uncancellable()}</p>
		{/if}

		{#if error}
			<p class="text-destructive text-xs">{error}</p>
		{/if}
	</div>
{/if}
