<script lang="ts">
	// The signed-in account's own data (SEC-6): a copy of what the app holds
	// about it, and closing it, without writing to an administrator. Both act on
	// this account only; an administrator closes OTHER accounts from the console.
	import { goto } from '$app/navigation';
	import { Download } from '@lucide/svelte';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import RecentMfaDialog from '#lib/components/admin/RecentMfaDialog.svelte';
	import UserDeletionProgress from '#lib/components/admin/UserDeletionProgress.svelte';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import DeleteAccountDialog from './DeleteAccountDialog.svelte';
	import PreferenceSection from './PreferenceSection.svelte';

	type Preview = components['schemas']['AccountDeletionPreview'];
	type Deletion = components['schemas']['UserDeletionOut'];

	let downloading = $state(false);
	let downloadError = $state<string | null>(null);
	let preview = $state<Preview | null>(null);
	let previewError = $state<string | null>(null);
	let dialogOpen = $state(false);
	let deletion = $state<Deletion | null>(null);

	const [noticeBefore, noticeAfter] = around((notice) => m.account_data_notice({ notice }));

	async function download() {
		downloading = true;
		downloadError = null;
		// Read off the response, not the error: the contract documents only the
		// 200, so the error branch is typed as one that cannot happen.
		const { data, response } = await api.GET('/api/v1/auth/me/export', {
			parseAs: 'blob'
		});
		downloading = false;
		if (!response.ok || !data) {
			downloadError =
				response.status === 429 ? m.account_data_rate_limited() : m.account_data_failed();
			return;
		}
		// The server names the file for the day it was made.
		const disposition = response.headers.get('content-disposition') ?? '';
		const url = URL.createObjectURL(data as Blob);
		const anchor = document.createElement('a');
		anchor.href = url;
		anchor.download = /filename="([^"]+)"/.exec(disposition)?.[1] ?? 'ghsci-my-data.json';
		anchor.click();
		URL.revokeObjectURL(url);
	}

	// Asked when the button is pressed, not on mount: the project count it
	// states must be the one the deletion will act on, not one from an hour ago.
	async function startDeletion() {
		previewError = null;
		const { data, error } = await api.GET('/api/v1/auth/me/deletion');
		if (error || !data) {
			previewError = m.account_delete_preview_failed();
			return;
		}
		preview = data;
		dialogOpen = true;
	}

	// What signing out does (AccountMenu). The server already ended every
	// session of this account; this ends the tab's idea of one.
	function finish() {
		authStore.clear();
		issuedInvites.clear();
		void goto('/login');
	}
</script>

<!-- An administrator's proof is the recent-MFA prompt, which has to be mounted
	 on the page that can ask for it. -->
{#if authStore.isAdmin}
	<RecentMfaDialog />
{/if}

<ConfigSection title={m.preferences_account()} description={m.account_preferences_description()}>
	{#if deletion}
		<PreferenceSection class="max-w-2xl">
			<InlineMessage
				variant="success"
				title={m.account_deleted_title()}
				description={m.account_deleted_description()}
			/>
			<UserDeletionProgress operationId={deletion.operation_id} initial={deletion} follow={false} />
			<div>
				<Button onclick={finish}>{m.account_deleted_continue()}</Button>
			</div>
		</PreferenceSection>
	{:else if authStore.user}
		<PreferenceSection
			class="max-w-2xl"
			title={m.account_data_title()}
			description={m.account_data_description()}
		>
			<div>
				<Button variant="outline" onclick={download} disabled={downloading} loading={downloading}>
					{#if !downloading}<Download class="size-4" aria-hidden="true" />{/if}
					{downloading ? m.account_data_downloading() : m.account_data_download()}
				</Button>
			</div>
			{#if downloadError}
				<InlineMessage variant="error" title={downloadError} />
			{/if}
			<p class="text-muted-foreground text-xs">
				{noticeBefore}<a href="/privacy" class="text-foreground underline underline-offset-4">
					{m.privacy_notice_link()}
				</a>{noticeAfter}
			</p>
		</PreferenceSection>

		<PreferenceSection
			class="border-destructive/40 max-w-2xl"
			title={m.account_delete_title()}
			description={m.account_delete_description()}
		>
			<div>
				<Button variant="destructive" onclick={startDeletion}>
					{m.account_delete_open()}
				</Button>
			</div>
			{#if previewError}
				<InlineMessage variant="error" title={previewError} />
			{/if}
		</PreferenceSection>
	{:else}
		<!-- A `disabled` deployment has no accounts; the section is hidden there,
			 and this answers someone who typed its address. -->
		<InlineMessage variant="info" title={m.account_none()} />
	{/if}
</ConfigSection>

{#if preview && authStore.user}
	<DeleteAccountDialog
		bind:open={dialogOpen}
		{preview}
		email={authStore.user.email}
		ondeleted={(started) => (deletion = started)}
	/>
{/if}
