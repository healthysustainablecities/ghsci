<script lang="ts">
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';

	// Follows one account deletion. **There is no cancel affordance, and that is
	// deliberate** — a half-deleted account cannot be un-deleted, so a Cancel
	// button would be a lie about what the system can do.
	//
	// `blocked` is shown as WAITING, not failing: a workflow is still running on
	// one of the captured projects, and the operation resumes on its own when
	// that clears. Only a terminal failure offers Retry.

	let { operationId, onfinished }: { operationId: string; onfinished?: () => void } = $props();

	type Deletion = {
		operation_id: string;
		status: string;
		error_category: string | null;
		detail: string | null;
		projects_total: number;
		projects_deleted: number;
		cancellable: boolean;
	};

	let deletion = $state<Deletion | null>(null);
	let error = $state<string | null>(null);
	let retrying = $state(false);

	const finished = $derived(deletion?.status === 'done' || deletion?.status === 'failed');
	const label = $derived(
		{
			frozen: 'Deleting projects',
			projects_deleted: 'Removing uploads',
			uploads_removed: 'Removing the account',
			done: 'Deleted',
			failed: 'Stopped'
		}[deletion?.status ?? ''] ?? deletion?.status
	);

	async function poll() {
		const { data, error: err } = await api.GET('/api/v1/admin/user-deletions/{operation_id}', {
			params: { path: { operation_id: operationId } }
		});
		if (err) {
			error = problemMessage(err, 'Could not read that deletion.');
			return;
		}
		const previous = deletion?.status;
		deletion = data as Deletion;
		if (deletion.status === 'done' && previous !== 'done') onfinished?.();
	}

	$effect(() => {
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
			error = problemMessage(err, 'Could not resume that deletion.');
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
				{deletion.projects_deleted} of {deletion.projects_total} projects
			</p>
		</div>

		{#if deletion.error_category === 'blocked'}
			<p class="text-muted-foreground text-xs">
				Waiting for a workflow to finish. This resumes on its own — nothing is stuck.
				{#if deletion.detail}<br />{deletion.detail}{/if}
			</p>
		{:else if deletion.status === 'failed'}
			<p class="text-destructive text-xs">{deletion.detail ?? 'The deletion stopped.'}</p>
			<Button variant="outline" size="sm" disabled={retrying} onclick={retry}>
				{retrying ? 'Resuming…' : 'Retry'}
			</Button>
		{:else if deletion.status !== 'done'}
			<p class="text-muted-foreground text-xs">
				This cannot be cancelled. The account is already signed out and disabled.
			</p>
		{/if}

		{#if error}
			<p class="text-destructive text-xs">{error}</p>
		{/if}
	</div>
{/if}
