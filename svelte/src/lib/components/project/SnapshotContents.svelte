<script lang="ts">
	// What a saved snapshot was made from: each input's period, release and the day it
	// was retrieved, and the files kept. Read only once opened.
	import { createQuery } from '@tanstack/svelte-query';
	import { api } from '#lib/api/client.js';
	import { pollInterval } from '#lib/api/queryClient.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { unwrap } from '#lib/api/submit.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import SnapshotRerun from './SnapshotRerun.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { formatBytes, formatCalendarDate, formatDate } from '#lib/utils.js';

	type Contents = components['schemas']['CitySnapshotDetails'];
	type Input = components['schemas']['InputVintage'];

	let { projectId, snapshotId }: { projectId: string; snapshotId: string } = $props();

	let open = $state(false);
	const contents = createQuery(() => ({
		queryKey: queryKeys.citySnapshot(projectId, snapshotId),
		enabled: open,
		staleTime: Infinity, // of a snapshot only its re-run changes
		refetchInterval: pollInterval<Contents>((held) =>
			held?.rerun?.status === 'running' ? 3000 : false
		),
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}', {
					params: { path: { project_id: projectId, snapshot_id: snapshotId } }
				})
			)
	}));

	function dates(input: Input): string {
		// a year, a day, or the first and last of several
		const period = input.describes?.split('/').map(formatCalendarDate).join(' – ');
		return [
			period && input.projection ? m.snapshots_projection({ year: period }) : period,
			input.release,
			input.retrieved_at && m.snapshots_retrieved({ date: formatDate(input.retrieved_at) })
		]
			.filter(Boolean)
			.join(' · ');
	}
</script>

<details class="text-muted-foreground mt-1 text-xs" bind:open>
	<summary class="w-fit cursor-pointer hover:underline">{m.snapshots_details()}</summary>
	<div class="mt-2 space-y-2">
		<QueryState
			loading={open && contents.isPending}
			loadingMessage={m.snapshots_details_loading()}
			failed={contents.isLoadingError && m.snapshots_details_failed()}
			onretry={() => void contents.refetch()}
		>
			{#if contents.data}
				{const held = $derived(contents.data)}
				<SnapshotRerun {projectId} {snapshotId} rerun={held.rerun} />
				<p>
					{m.snapshots_made({ year: held.target_year, version: held.code_versions.join(', ') })}
				</p>
				<ul class="space-y-2">
					{#each held.inputs as input, i (i)}
						<li>
							<p class="text-foreground">
								{#if input.url}
									<a class="underline" href={input.url} target="_blank" rel="noopener noreferrer">
										{input.title}
									</a>
								{:else}
									{input.title}
								{/if}
							</p>
							<p>{dates(input)}</p>
							{#if input.sha256}
								<p class="font-mono break-all">{m.snapshots_sha256({ digest: input.sha256 })}</p>
							{/if}
							{#if input.scene_ids?.length}
								<details>
									<summary class="w-fit cursor-pointer hover:underline">
										{m.snapshots_scenes({ count: input.scene_ids.length })}
									</summary>
									<ul class="mt-1 max-h-48 overflow-y-auto font-mono break-all">
										{#each input.scene_ids as scene (scene)}
											<li>{scene}</li>
										{/each}
									</ul>
								</details>
							{/if}
						</li>
					{:else}
						<li>{m.snapshots_no_inputs()}</li>
					{/each}
				</ul>
				<details>
					<summary class="w-fit cursor-pointer hover:underline">
						{m.snapshots_files({ count: held.files.length })}
					</summary>
					<ul class="mt-1 max-h-64 space-y-1 overflow-y-auto break-all">
						{#each held.files as file (file.path)}
							<li>
								<p>{file.path} · {formatBytes(file.size_bytes)}</p>
								<p class="font-mono">{file.sha256}</p>
							</li>
						{/each}
					</ul>
				</details>
				{#if held.not_kept.length}
					<p class="break-all">{m.snapshots_not_kept({ files: held.not_kept.join(', ') })}</p>
				{/if}
			{/if}
		</QueryState>
	</div>
</details>
