<script lang="ts">
	// Accept an invitation (21_MULTI_USER.md §4.5). The raw token arrives in the
	// URL FRAGMENT (`/invite#token=...`) — never a query param — so it is never
	// sent to the server in a request line and never lands in an access log or
	// browser history. We read it, strip it immediately with replaceState, probe
	// it by POST, then accept by POST.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { api } from '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import ProviderButtons from '$lib/components/auth/ProviderButtons.svelte';

	let token = $state<string | null>(null);
	let email = $state('');
	let existingAccount = $state(false);
	let password = $state('');
	let confirm = $state('');
	let error = $state<string | null>(null);
	let loading = $state(true);
	let busy = $state(false);

	onMount(async () => {
		const hash = window.location.hash;
		const match = /token=([^&]+)/.exec(hash);
		// Strip the fragment from the visible URL + history immediately.
		history.replaceState(null, '', window.location.pathname + window.location.search);
		if (!match) {
			error = 'This invite link is missing its token. Ask an administrator for a new one.';
			loading = false;
			return;
		}
		token = decodeURIComponent(match[1]);
		const { data, error: err } = await api.POST('/api/v1/auth/invites/probe', {
			body: { token }
		});
		loading = false;
		if (err || !data) {
			error = 'This invite is not valid. It may have expired or already been used.';
			token = null;
			return;
		}
		email = data.email;
		existingAccount = data.existing_account;
	});

	async function accept(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		if (password.length < 15) {
			error = 'Password must be at least 15 characters.';
			return;
		}
		if (password !== confirm) {
			error = 'Passwords do not match.';
			return;
		}
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/invites/accept', {
			body: { token: token as string, password }
		});
		busy = false;
		if (err || !data) {
			error = 'Could not complete sign-up. The invite may have expired; ask for a new one.';
			return;
		}
		authStore.setUser(data);
		// An admin now goes through TOTP enrollment on the login route's TOTP
		// step; a member lands in the app.
		await goto(data.mfa_required ? '/login' : '/');
	}
</script>

<div class="space-y-6">
	<div class="space-y-1">
		<h1 class="text-xl font-semibold">
			{existingAccount ? 'Reset your password' : 'Create your account'}
		</h1>
		{#if email}
			<p class="text-muted-foreground text-sm">for <span class="font-medium">{email}</span></p>
		{/if}
	</div>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if loading}
		<p class="text-muted-foreground text-sm">Checking your invitation…</p>
	{:else if token}
		<form class="space-y-4" onsubmit={accept}>
			<div class="space-y-2">
				<Label for="password">Password</Label>
				<Input
					id="password"
					type="password"
					bind:value={password}
					autocomplete="new-password"
					required
				/>
				<p class="text-muted-foreground text-xs">At least 15 characters.</p>
			</div>
			<div class="space-y-2">
				<Label for="confirm">Confirm password</Label>
				<Input
					id="confirm"
					type="password"
					bind:value={confirm}
					autocomplete="new-password"
					required
				/>
			</div>
			<Button type="submit" class="w-full" disabled={busy}>
				{existingAccount ? 'Reset password' : 'Create account'}
			</Button>
		</form>
		<!-- The probe above set the one-time invite-flow cookie; OAuth start
			 consumes it, so the provider link carries no invite token (§4.5). -->
		<ProviderButtons />
	{/if}
</div>
