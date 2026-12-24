<script lang="ts">
	// The snapshots saved of this city. Each keeps a run's results and the files
	// they were made from, so what the project does next cannot change them.
	import { browser } from '$app/env';
	import { Download, Trash2 } from '@lucide/svelte';
	import { createQuery, useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled, unwrap } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import SnapshotComparison from './SnapshotComparison.svelte';
	import SnapshotContents from './SnapshotContents.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { formatBytes, formatDate } from '#lib/utils.js';

	type CitySnapshot = components['schemas']['CitySnapshot'];

	let { projectId }: { projectId: string } = $props();

	const client = useQueryClient();
	const snapshots = createQuery(() => ({
		queryKey: queryKeys.citySnapshots(projectId),
		enabled: browser && !!projectId,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/city-snapshots', {
					params: { path: { project_id: projectId } }
				})
			)
	}));

	let label = $state('');
	let saving = $state(false);
	let failure = $state<{ title: string; description: string } | null>(null);
	let deleting = $state<CitySnapshot | null>(null);
	let confirmOpen = $state(false);

	async function save(event: SubmitEvent) {
		event.preventDefault();
		const name = label.trim();
		if (!name || saving) return;
		const id = projectId;
		failure = null;
		saving = true;
		const { error } = await settled(
			api.POST('/api/v1/projects/{project_id}/city-snapshots', {
				params: { path: { project_id: id } },
				body: { label: name }
			})
		);
		saving = false;
		if (error) {
			failure = { title: m.snapshots_save_failed(), description: problemMessage(error, '') };
			return;
		}
		label = '';
		toast.success(m.snapshots_saved({ label: name }));
		await client.invalidateQueries({ queryKey: queryKeys.citySnapshots(id) });
	}

	async function remove() {
		const id = projectId;
		if (!deleting) return;
		failure = null;
		const { error } = await settled(
			api.DELETE('/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}', {
				params: { path: { project_id: id, snapshot_id: deleting.id } }
			})
		);
		if (error)
			failure = { title: m.snapshots_delete_failed(), description: problemMessage(error, '') };
		await client.invalidateQueries({ queryKey: queryKeys.citySnapshots(id) });
	}
</script>

<section class="bg-card space-y-4 rounded-lg border p-4" aria-labelledby="snapshots-title">
	<div>
		<h2 id="snapshots-title" class="font-semibold">{m.snapshots_title()}</h2>
		<p class="text-muted-foreground text-sm">{m.snapshots_description()}</p>
	</div>

	<form class="flex flex-wrap items-end gap-3" onsubmit={save}>
		<div class="w-full max-w-sm space-y-2">
			<Label for="snapshot-label">{m.snapshots_label()}</Label>
			<Input
				id="snapshot-label"
				bind:value={label}
				maxlength={120}
				autocomplete="off"
				placeholder={m.snapshots_label_placeholder()}
			/>
		</div>
		<Button type="submit" disabled={saving || !label.trim()}>
			{saving ? m.snapshots_saving() : m.snapshots_save()}
		</Button>
	</form>

	{#if failure}
		<InlineMessage variant="error" title={failure.title} description={failure.description} />
	{/if}

	{#if snapshots.isError}
		<InlineMessage
			variant="error"
			title={m.snapshots_load_failed()}
			description={problemMessage(snapshots.error, '')}
		/>
	{:else if snapshots.data?.length}
		<ul class="divide-y">
			{#each snapshots.data as snapshot (snapshot.id)}
				<li class="flex items-start justify-between gap-3 py-3 first:pt-0 last:pb-0">
					<div class="min-w-0 flex-1">
						<p class="text-sm font-medium break-words">{snapshot.label}</p>
						<p class="text-muted-foreground text-xs">
							{m.snapshots_item({
								results: formatDate(snapshot.results_at),
								saved: formatDate(snapshot.saved_at),
								size: formatBytes(snapshot.size_bytes)
							})}
						</p>
						<SnapshotContents {projectId} snapshotId={snapshot.id} />
					</div>
					<Button
						variant="ghost"
						size="icon"
						class="text-muted-foreground"
						aria-label={m.snapshots_download({ label: snapshot.label })}
						href={`/api/v1/projects/${projectId}/city-snapshots/${snapshot.id}/export`}
						download
					>
						<Download class="size-4" aria-hidden="true" />
					</Button>
					<Button
						variant="ghost"
						size="icon"
						class="text-muted-foreground hover:text-destructive"
						aria-label={m.snapshots_delete({ label: snapshot.label })}
						onclick={() => {
							deleting = snapshot;
							confirmOpen = true;
						}}
					>
						<Trash2 class="size-4" aria-hidden="true" />
					</Button>
				</li>
			{/each}
		</ul>
		<p class="text-muted-foreground text-xs">{m.snapshots_download_note()}</p>
		{#if snapshots.data.length > 1}
			<SnapshotComparison {projectId} snapshots={snapshots.data} />
		{/if}
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={m.snapshots_delete_title({ label: deleting?.label ?? '' })}
	description={m.snapshots_delete_description()}
	onconfirm={remove}
/>
