<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { goto } from '$app/navigation';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import { loginUrl } from '#lib/nav/authPaths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { formatNumber } from '#lib/utils.js';

	// Closing your own account (`DELETE /api/v1/auth/me`). The same deletion an
	// administrator starts from the console, so the dialog says what that does:
	// the projects and uploads go with the account, nothing is cancellable once
	// it starts, and backups keep copies until they age out.
	//
	// It asks for the one proof the server will (`preview.reauthentication`):
	// the password; for an administrator, a fresh authenticator code through
	// the recent-MFA prompt; for an account that signs in only with Google or
	// GitHub, a recent sign-in — so a session left open on a shared
	// machine cannot be used to delete the account behind it.

	type Preview = components['schemas']['AccountDeletionPreview'];
	type Deletion = components['schemas']['UserDeletionOut'];

	let {
		open = $bindable(false),
		preview,
		email,
		ondeleted
	}: {
		open?: boolean;
		preview: Preview;
		email: string;
		ondeleted: (deletion: Deletion) => void;
	} = $props();

	let typed = $state('');
	let password = $state('');
	let busy = $state(false);
	let error = $state<{ code: unknown; message: string } | null>(null);
	const errorOf = (code: string) => (error?.code === code ? error.message : null);

	// A fresh form every time it opens: a password typed for an attempt that was
	// cancelled must not be sitting there for the next person at the keyboard.
	$effect(() => {
		if (open) {
			typed = '';
			password = '';
			error = null;
		}
	});

	const needsSignIn = $derived(preview.reauthentication === 'sign_in' && !preview.reauthenticated);
	const matches = $derived(typed.trim().toLowerCase() === email.trim().toLowerCase());
	const ready = $derived(
		matches &&
			!preview.last_admin &&
			!needsSignIn &&
			(preview.reauthentication !== 'password' || password.length > 0)
	);
	const backups = $derived(
		preview.backup_retention_days
			? m.account_delete_backups({
					span: formatNumber(preview.backup_retention_days, {
						style: 'unit',
						unit: 'day',
						unitDisplay: 'long'
					})
				})
			: m.account_delete_backups_unstated()
	);

	// By the RFC 9457 `code`, never the wording, which is the server's and in
	// English.
	const REFUSALS: Record<string, () => string> = {
		confirmation_mismatch: m.account_delete_mismatch,
		invalid_credentials: m.account_delete_wrong_password,
		rate_limited: m.account_delete_rate_limited,
		recent_sign_in_required: m.account_delete_sign_in_again,
		last_active_admin: m.account_delete_last_admin,
		transfer_in_flight: m.account_delete_transfer
	};

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		if (!ready) return;
		busy = true;
		error = null;
		const call = () =>
			api.DELETE('/api/v1/auth/me', {
				body: {
					confirm_email: typed,
					current_password: preview.reauthentication === 'password' ? password : null
				}
			});
		// The administrator's proof is the recent-MFA prompt every other
		// sensitive administration uses: it appears, and the call runs again.
		const { data, error: err } =
			preview.reauthentication === 'authenticator' ? await withRecentMfa(call) : await call();
		busy = false;
		if (err || !data) {
			const code = (err as { code?: unknown } | undefined)?.code;
			error = {
				code,
				message: (typeof code === 'string' && REFUSALS[code]?.()) || m.account_delete_failed()
			};
			return;
		}
		open = false;
		ondeleted(data);
	}

	async function signInAgain() {
		await api.POST('/api/v1/auth/logout', {});
		authStore.clear();
		await goto(loginUrl('/preferences/account'));
	}
</script>

<AlertDialog.Root bind:open>
	<AlertDialog.Overlay />
	<AlertDialog.Content class="max-w-md">
		<AlertDialog.Title>{m.account_delete_dialog_title()}</AlertDialog.Title>
		<AlertDialog.Description>{m.account_delete_dialog_description()}</AlertDialog.Description>

		<ul class="list-disc space-y-1.5 pl-5 text-sm">
			<li>{m.account_delete_signed_out()}</li>
			<li>
				{preview.projects
					? m.account_delete_projects({ count: preview.projects })
					: m.account_delete_uploads()}
			</li>
			<li>{m.account_delete_kept()}</li>
			<li>{backups}</li>
			<li class="font-medium">{m.account_delete_final()}</li>
		</ul>
		<p class="text-muted-foreground text-xs">{m.account_delete_export_first()}</p>

		{#if preview.last_admin}
			<InlineMessage variant="warning" title={m.account_delete_last_admin()} />
			<div class="flex justify-end">
				<Button type="button" variant="outline" size="sm" onclick={() => (open = false)}>
					{m.confirm_cancel()}
				</Button>
			</div>
		{:else if needsSignIn}
			<InlineMessage variant="warning" title={m.account_delete_sign_in_again()} />
			<div class="flex justify-end gap-2">
				<Button type="button" variant="outline" size="sm" onclick={() => (open = false)}>
					{m.confirm_cancel()}
				</Button>
				<Button type="button" size="sm" onclick={signInAgain}>
					{m.account_delete_sign_in_again_action()}
				</Button>
			</div>
		{:else}
			<form class="space-y-4" onsubmit={submit}>
				<AuthField
					id="delete-account-email"
					label={m.account_delete_type_email({ email })}
					error={errorOf('confirmation_mismatch')}
				>
					{#snippet children(field)}
						<Input {...field} type="email" bind:value={typed} autocomplete="off" required />
					{/snippet}
				</AuthField>
				{#if preview.reauthentication === 'password'}
					<AuthField
						id="delete-account-password"
						label={m.account_delete_password()}
						error={errorOf('invalid_credentials')}
					>
						{#snippet children(field)}
							<PasswordInput
								{...field}
								bind:value={password}
								autocomplete="current-password"
								required
							/>
						{/snippet}
					</AuthField>
				{/if}
				{#if error && !errorOf('confirmation_mismatch') && !errorOf('invalid_credentials')}
					<InlineMessage variant="error" title={error.message} />
				{/if}
				<div class="flex justify-end gap-2">
					<Button type="button" variant="outline" size="sm" onclick={() => (open = false)}>
						{m.confirm_cancel()}
					</Button>
					<Button
						type="submit"
						variant="destructive"
						size="sm"
						disabled={busy || !ready}
						loading={busy}
					>
						{busy ? m.account_delete_deleting() : m.account_delete_confirm()}
					</Button>
				</div>
			</form>
		{/if}
	</AlertDialog.Content>
</AlertDialog.Root>
