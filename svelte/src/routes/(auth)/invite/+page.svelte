<script lang="ts">
	// Accept an invitation (21_MULTI_USER.md §4.5). The raw token arrives in the
	// URL FRAGMENT (`/invite#token=...`) — never a query param — so it is never
	// sent to the server in a request line and never lands in an access log or
	// browser history. We read it, strip it immediately with replaceState, probe
	// it by POST, then accept by POST.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PasswordInput } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import ProviderButtons from '#lib/components/auth/ProviderButtons.svelte';
	import { inviteFailureMessage } from '#lib/auth/inviteErrors.js';
	import * as m from '#lib/paraglide/messages.js';

	let token = $state<string | null>(null);
	let email = $state('');
	let existingAccount = $state(false);
	let password = $state('');
	let confirm = $state('');
	let error = $state<string | null>(null);
	let loading = $state(true);
	let busy = $state(false);

	/** Read the token out of the fragment and probe it.
	 *
	 *  Called on mount AND on `hashchange`, and the second one is not
	 *  theoretical: pasting a fresh invite URL into a tab already sitting on
	 *  /invite changes only the fragment, so the browser does not reload and
	 *  `onMount` never runs again. Because the first visit already stripped the
	 *  fragment with replaceState, the page would then report "missing its
	 *  token" for a link that is perfectly good — and the user's obvious next
	 *  move, asking for another invite, reproduces it exactly.
	 */
	async function readInviteFromFragment() {
		loading = true;
		error = null;
		const match = /token=([^&]+)/.exec(window.location.hash);
		// Strip the fragment from the visible URL + history immediately, so the
		// token cannot be shoulder-surfed out of the address bar or recovered
		// from history. Done before any await.
		history.replaceState(null, '', window.location.pathname + window.location.search);
		if (!match) {
			error = 'This invite link is missing its token. Ask an administrator for a new one.';
			token = null;
			loading = false;
			return;
		}
		token = decodeURIComponent(match[1]);
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/invites/probe', {
				body: { token }
			})
		);
		loading = false;
		if (err || !data) {
			error = inviteFailureMessage(response?.status, window.location.origin);
			token = null;
			return;
		}
		email = data.email;
		existingAccount = data.existing_account;
	}

	onMount(() => {
		void readInviteFromFragment();
		const onHashChange = () => void readInviteFromFragment();
		window.addEventListener('hashchange', onHashChange);
		return () => window.removeEventListener('hashchange', onHashChange);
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
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/invites/accept', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (err || !data) {
			// Same three cases as the probe: a refused origin or an unreachable
			// store must not be reported as a spent invitation.
			// Otherwise the server says which it is: a refused password leaves
			// the invitation good, so "ask for a new one" would be wrong there.
			if (!response || response.status === 403 || response.status === 503)
				error = inviteFailureMessage(response?.status, window.location.origin);
			else if (response.status === 429) error = m.login_too_many_attempts();
			else
				error = problemMessage(
					err,
					'Could not complete sign-up. The invite may have expired; ask for a new one.'
				);
			return;
		}
		authStore.setUser(data);
		// An admin now goes through TOTP enrollment on the login route's TOTP
		// step; a member lands in the app.
		await goto(data.mfa_required ? '/login' : '/');
	}
</script>

<div class="mx-auto w-full max-w-sm space-y-6">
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
		<LoadingState size="inline" message={m.invite_checking()} />
	{:else if token}
		<form class="space-y-4" onsubmit={accept}>
			<div class="space-y-2">
				<Label for="password">Password</Label>
				<PasswordInput id="password" bind:value={password} autocomplete="new-password" required />
				<p class="text-muted-foreground text-xs">At least 15 characters.</p>
			</div>
			<div class="space-y-2">
				<Label for="confirm">Confirm password</Label>
				<PasswordInput id="confirm" bind:value={confirm} autocomplete="new-password" required />
			</div>
			<Button type="submit" class="w-full" disabled={busy}>
				{existingAccount ? 'Reset password' : 'Create account'}
			</Button>
		</form>
		<!-- The probe above set the one-time invite-flow cookie; OAuth start
			 consumes it, so the provider link carries no invite token (§4.5). -->
		<ProviderButtons divider={{ label: 'or continue with', above: true }} />
	{/if}
</div>
