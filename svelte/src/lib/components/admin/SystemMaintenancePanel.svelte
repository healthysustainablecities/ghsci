<script lang="ts">
	import { goto } from '$app/navigation';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import { ConfirmedAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { ActionRow } from '#lib/components/ui/action-row/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { resetAllClientState } from '#lib/stores/resetAll.js';
	import { formatBytes } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { Database, RefreshCw, Trash2 } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	type StorageUsage = components['schemas']['StorageUsage'];

	const queryClient = useQueryClient();
	let usage = $state<StorageUsage | null>(null);
	let usageLoading = $state(false);
	let usageFailed = $state<string | null>(null);
	const action = new ConfirmedAction();
	let listing = $state(false);

	const bytesOf = (key: string) => usage?.categories.find((item) => item.key === key)?.bytes ?? 0;
	const downloadsBytes = $derived(bytesOf('downloads'));
	const scratchBytes = $derived(bytesOf('scratch'));

	async function loadUsage() {
		usageLoading = true;
		usageFailed = null;
		const { data, error } = await settled(api.GET('/api/v1/system/storage'));
		usageLoading = false;
		if (error || !data) {
			const message = problemMessage(error, m.admin_system_usage_failed());
			if (usage) action.error = message;
			else usageFailed = message;
			return;
		}
		usage = data;
	}

	onMount(loadUsage);

	/** How many projects the Clear downloads warning names before "and N more". */
	const LISTED_PROJECTS = 5;

	function namesOf(projects: { name: string }[]): string {
		const shown = projects.slice(0, LISTED_PROJECTS).map((project) => project.name);
		const more = projects.length - shown.length;
		const names = shown.join(', ');
		return more > 0 ? m.admin_system_downloads_more({ projects: names, count: more }) : names;
	}

	async function clearDownloads() {
		// Projects reading a source its provider replaces in place may not
		// download the same copy again: they move on only through the update check.
		// The dialog opens whatever the list does: it only warns. While the list
		// loads, the button stays focusable (aria-disabled), so focus stays on it.
		if (listing) return;
		listing = true;
		let stuck: string;
		try {
			const { data: pinned, error } = await api.GET('/api/v1/system/cache/pinned-projects');
			if (error) throw error;
			stuck = pinned?.length
				? ` ${m.admin_system_downloads_stuck({ projects: namesOf(pinned) })}`
				: '';
		} catch {
			stuck = ` ${m.admin_system_downloads_unlisted()}`;
		} finally {
			listing = false;
		}
		action.ask({
			title: m.admin_system_downloads_confirm(),
			description: m.admin_system_downloads_warning() + stuck,
			confirmLabel: m.admin_system_downloads_action(),
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/cache'));
				if (error) throw new Error(problemMessage(error, m.admin_system_downloads_failed()));
				action.notice = m.admin_system_downloads_done();
				await loadUsage();
			}
		});
	}

	function clearScratch() {
		action.ask({
			title: m.admin_system_scratch_confirm(),
			description: m.admin_system_scratch_warning(),
			confirmLabel: m.admin_system_scratch_action(),
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/scratch'));
				if (error) throw new Error(problemMessage(error, m.admin_system_scratch_failed()));
				action.notice = m.admin_system_scratch_done();
				await loadUsage();
			}
		});
	}

	function deleteAllResults() {
		action.ask({
			title: m.admin_system_results_confirm(),
			description: m.admin_system_results_warning(),
			confirmLabel: m.admin_system_results_action(),
			requireText: 'DELETE ALL RESULTS',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/indicator-results'));
				if (error) throw new Error(problemMessage(error, m.admin_system_results_failed()));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicatorsAll() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
				action.notice = m.admin_system_results_done();
				await loadUsage();
			}
		});
	}

	function factoryReset() {
		action.ask({
			title: m.admin_system_reset_confirm(),
			description: m.admin_system_reset_warning(),
			confirmLabel: m.admin_system_reset_action(),
			requireText: 'DELETE EVERYTHING',
			run: async () => {
				const { error } = await withRecentMfa(() =>
					api.POST('/api/v1/system/reset', { body: { confirm: 'DELETE EVERYTHING' } })
				);
				if (error) throw new Error(problemMessage(error, m.admin_system_reset_failed()));

				// Every live project reference became invalid at the same instant.
				resetAllClientState(queryClient);
				toast.success(m.admin_system_reset_done());
				await goto('/');
			}
		});
	}
</script>

<div class="max-w-3xl space-y-6">
	<header class="space-y-1">
		<h2 class="text-xl font-semibold tracking-tight">{m.admin_system_title()}</h2>
		<p class="text-muted-foreground text-sm">
			{m.admin_system_intro()}
		</p>
	</header>

	{#if action.error}
		<InlineMessage variant="error" title={action.error} />
	{/if}
	{#if action.notice}
		<InlineMessage variant="success" title={action.notice} />
	{/if}

	<Card>
		<div class="flex items-center justify-between gap-4">
			<h3 class="flex items-center gap-2 text-base font-semibold tracking-tight">
				<Database class="size-4" aria-hidden="true" />
				{m.admin_system_usage()}
			</h3>
			<Button
				variant="outline"
				size="sm"
				onclick={loadUsage}
				disabled={usageLoading || action.busy}
			>
				{#if usageLoading}
					<Spinner class="size-4" aria-hidden="true" />
				{:else}
					<RefreshCw class="size-4" aria-hidden="true" />
				{/if}
				{m.admin_system_refresh()}
			</Button>
		</div>
		<QueryState
			loading={!usage}
			loadingMessage={m.admin_system_usage_loading()}
			failed={usageFailed}
			onretry={loadUsage}
			empty={usage?.categories.length === 0}
		>
			{#snippet emptyState()}
				<p class="text-muted-foreground text-sm">{m.admin_system_usage_none()}</p>
			{/snippet}
			<dl class="divide-border divide-y text-sm">
				{#each usage?.categories ?? [] as category (category.key)}
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">{category.label}</dt>
						<dd class="font-mono">{formatBytes(category.bytes)}</dd>
					</div>
				{/each}
				<div class="flex items-center justify-between py-2 font-semibold">
					<dt>{m.admin_system_total()}</dt>
					<dd class="font-mono">
						{formatBytes(usage?.total_bytes)}
					</dd>
				</div>
			</dl>
			{#each usage?.warnings ?? [] as warning (warning)}
				<p class="text-destructive text-xs">{warning}</p>
			{/each}
		</QueryState>
	</Card>

	<Card class="space-y-5">
		<h3 class="border-b pb-2 text-base font-semibold tracking-tight">{m.admin_system_reclaim()}</h3>
		<ActionRow
			title={m.admin_system_downloads()}
			description={m.admin_system_downloads_description()}
			note={downloadsBytes === 0 ? m.admin_system_nothing() : undefined}
		>
			<Button
				variant="outline"
				size="sm"
				onclick={() => void clearDownloads()}
				disabled={action.busy || downloadsBytes === 0}
				aria-disabled={listing}
			>
				<Trash2 class="size-4" aria-hidden="true" />
				{m.admin_system_clear()}
			</Button>
		</ActionRow>
		<ActionRow
			title={m.admin_system_scratch()}
			description={m.admin_system_scratch_description()}
			note={scratchBytes === 0 ? m.admin_system_nothing() : undefined}
		>
			<Button
				variant="outline"
				size="sm"
				onclick={clearScratch}
				disabled={action.busy || scratchBytes === 0}
			>
				<Trash2 class="size-4" aria-hidden="true" />
				{m.admin_system_clear()}
			</Button>
		</ActionRow>
	</Card>

	<Card class="border-destructive/40 space-y-5">
		<h3
			class="text-destructive border-destructive/30 border-b pb-2 text-base font-semibold tracking-tight"
		>
			{m.maintenance_danger_zone()}
		</h3>
		<ActionRow title={m.admin_system_results()} description={m.admin_system_results_description()}>
			<Button variant="destructive" size="sm" onclick={deleteAllResults} disabled={action.busy}>
				<Trash2 class="size-4" aria-hidden="true" />
				{m.admin_system_results_button()}
			</Button>
		</ActionRow>
		<ActionRow
			title={m.admin_system_reset()}
			description={m.admin_system_reset_description()}
			class="border-destructive/20 border-t pt-5"
		>
			<Button variant="destructive" size="sm" onclick={factoryReset} disabled={action.busy}>
				<Trash2 class="size-4" aria-hidden="true" />
				{m.admin_system_reset_action()}
			</Button>
		</ActionRow>
	</Card>
</div>

<ConfirmedActionDialog {action} />
