<script lang="ts">
	// Runs a saved snapshot again from the files it keeps, and says how the results
	// compare with those it holds.
	import { useQueryClient } from '@tanstack/svelte-query';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate, formatDateTime } from '#lib/utils.js';

	let {
		projectId,
		snapshotId,
		rerun
	}: {
		projectId: string;
		snapshotId: string;
		rerun: components['schemas']['RerunState'] | null;
	} = $props();

	const client = useQueryClient();
	let asking = $state(false);
	let failure = $state<{ title: string; description: string } | null>(null);

	const running = $derived(rerun?.status === 'running');
	const count = (verdict: string) =>
		rerun?.indicators?.filter((row) => row.verdict === verdict).length ?? 0;
	const different = $derived(rerun?.indicators?.filter((row) => row.verdict === 'different') ?? []);
	const missing = $derived(rerun?.indicators?.filter((row) => row.verdict === 'missing') ?? []);

	async function ask(method: 'POST' | 'DELETE') {
		const params = { path: { project_id: projectId, snapshot_id: snapshotId } };
		failure = null;
		asking = true;
		const { error } = await settled(
			method === 'POST'
				? api.POST('/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}/rerun', { params })
				: api.DELETE('/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}/rerun', {
						params
					})
		);
		if (error)
			failure = {
				title:
					method === 'POST' ? m.snapshots_rerun_start_failed() : m.snapshots_rerun_stop_failed(),
				description: problemMessage(error, '')
			};
		await client.invalidateQueries({
			queryKey: queryKeys.citySnapshot(params.path.project_id, params.path.snapshot_id)
		});
		asking = false;
	}
</script>

<div class="space-y-2" aria-live="polite">
	{#if rerun?.status === 'failed'}
		<InlineMessage
			variant="error"
			title={m.snapshots_rerun_failed()}
			description={rerun.error ?? ''}
		/>
	{:else if rerun?.status === 'succeeded'}
		<p class="text-foreground">
			{m.snapshots_rerun_same({
				date: formatDate(rerun.finished_at ?? rerun.started_at),
				version: (rerun.code_versions ?? []).join(', '),
				identical: count('identical'),
				total: rerun.indicators?.length ?? 0,
				near: count('within_tolerance')
			})}
		</p>
		{#if different.length}
			<div>
				<p>{m.snapshots_rerun_different()}</p>
				<ul class="max-h-48 overflow-y-auto break-all">
					{#each different as row (`${row.slug} ${row.network_mode}`)}
						<li>
							{row.max_difference
								? m.snapshots_rerun_row({
										slug: row.slug,
										changed: row.changed,
										values: row.values,
										difference: Number(row.max_difference.toPrecision(3))
									})
								: m.snapshots_rerun_row_places({
										slug: row.slug,
										changed: row.changed,
										values: row.values
									})}
						</li>
					{/each}
				</ul>
			</div>
		{/if}
		{#if missing.length}
			<p class="break-all">
				{m.snapshots_rerun_missing({ slugs: missing.map((row) => row.slug).join(', ') })}
			</p>
		{/if}
		{#if rerun.libraries?.length}
			<p class="break-all">
				{m.snapshots_rerun_libraries({
					libraries: rerun.libraries
						.map((one) => `${one.name} ${one.before ?? '–'} → ${one.now ?? '–'}`)
						.join(', ')
				})}
			</p>
		{/if}
	{/if}

	{#if running && rerun}
		<div class="flex flex-wrap items-center gap-2">
			<p class="text-foreground">
				{m.snapshots_rerun_running({ started: formatDateTime(rerun.started_at) })}
			</p>
			<Button variant="outline" size="sm" disabled={asking} onclick={() => ask('DELETE')}>
				{m.snapshots_rerun_stop()}
			</Button>
		</div>
	{:else}
		<div class="flex flex-wrap items-center gap-2">
			<Button variant="outline" size="sm" disabled={asking} onclick={() => ask('POST')}>
				{m.snapshots_rerun()}
			</Button>
			<p>{m.snapshots_rerun_description()}</p>
		</div>
	{/if}
	{#if failure}
		<InlineMessage variant="error" title={failure.title} description={failure.description} />
	{/if}
</div>
