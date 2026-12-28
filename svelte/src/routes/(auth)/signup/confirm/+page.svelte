<script lang="ts">
	// Confirm an account created on /login (spec §5). Like /invite, the token
	// rides in the URL FRAGMENT and is stripped at once. Unlike /invite there is
	// NO request on load: mail scanners that open links must not consume it —
	// only the button POSTs. The password chosen at sign-up is asked again
	// (owner decision 2026-12-18): knowing an approved address must not be
	// enough to plant an account. A wrong one does not use up the link.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { settled } from '#lib/api/submit.js';
	import { takeFragmentToken } from '#lib/auth/credentials.js';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import AuthFrame from '#lib/components/auth/AuthFrame.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { PasswordInput } from '#lib/components/ui/input/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';

	const token = takeFragmentToken();

	let password = $state('');
	let error = $state<string | null>(null);
	let passwordError = $state<string | null>(null);
	let refused = $state(false);
	let busy = $state(false);

	async function confirm(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		refused = false;
		passwordError = password ? null : m.signup_confirm_password_missing();
		if (passwordError) return;
		busy = true;
		const { data, response } = await settled(
			api.POST('/api/v1/auth/signup/confirm', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (!data) {
			// The server answers a wrong password and a dead link alike (one 404).
			if (response?.status === 404) refused = true;
			else if (response?.status === 429) error = m.login_too_many_attempts();
			else error = m.signup_confirm_failed();
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			// Not signed in yet: the second factor comes first.
			await goto('/login');
			return;
		}
		toast.success(m.signup_welcome(), {
			description: m.signup_welcome_body({ email: data.email })
		});
		await goto('/');
	}
</script>

<svelte:head><title>{m.signup_confirm_page_title()}</title></svelte:head>

<AuthFrame
	title={m.signup_confirm_title()}
	intro={token === null ? undefined : m.signup_confirm_body()}
>
	{#if token === null}
		<InlineMessage variant="error" title={m.signup_confirm_link_invalid()} />
		{@render links()}
	{:else}
		<form class="space-y-4" onsubmit={confirm} novalidate>
			<AuthField id="confirm-password" label={m.signup_confirm_password()} error={passwordError}>
				{#snippet children(field)}
					<PasswordInput
						{...field}
						bind:value={password}
						autocomplete="current-password"
						required
					/>
				{/snippet}
			</AuthField>
			{#if refused}
				<InlineMessage variant="error" title={m.signup_confirm_refused()} />
				{@render links()}
			{:else if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>{m.signup_confirm_button()}</Button>
		</form>
	{/if}
</AuthFrame>

{#snippet links()}
	<p class="text-sm">
		<a class="underline" href="/login">{m.signup_sign_in()}</a>
		·
		<a class="underline" href="/login?tab=create-account">{m.signup_submit()}</a>
	</p>
{/snippet}
