<script lang="ts">
	// Password login, then the §4.9 TOTP challenge for administrators. Errors
	// render in-page — the 401 middleware excludes /auth/* so a wrong password
	// does not bounce us away mid-attempt.
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api } from '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	let email = $state('');
	let password = $state('');
	let code = $state('');
	let recoveryCode = $state('');
	let useRecovery = $state(false);
	let step = $state<'password' | 'totp'>('password');
	let error = $state<string | null>(null);
	let busy = $state(false);

	function nextTarget(): string {
		const next = page.url.searchParams.get('next');
		return next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
	}

	async function submitPassword(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/login', {
			body: { email, password }
		});
		busy = false;
		if (err || !data) {
			error = 'Incorrect email or password.';
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			step = 'totp';
			return;
		}
		await goto(nextTarget());
	}

	async function submitTotp(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/totp/verify', {
			body: useRecovery ? { recovery_code: recoveryCode } : { code }
		});
		busy = false;
		if (err || !data) {
			error = useRecovery ? 'Invalid recovery code.' : 'Invalid authentication code.';
			return;
		}
		authStore.setUser(data);
		await goto(nextTarget());
	}
</script>

<div class="space-y-6">
	<div class="space-y-1">
		<h1 class="text-xl font-semibold">Sign in</h1>
		<p class="text-muted-foreground text-sm">Global Healthy &amp; Sustainable City Indicators</p>
	</div>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if step === 'password'}
		<form class="space-y-4" onsubmit={submitPassword}>
			<div class="space-y-2">
				<Label for="email">Email</Label>
				<Input id="email" type="email" bind:value={email} autocomplete="username" required />
			</div>
			<div class="space-y-2">
				<Label for="password">Password</Label>
				<Input
					id="password"
					type="password"
					bind:value={password}
					autocomplete="current-password"
					required
				/>
			</div>
			<Button type="submit" class="w-full" disabled={busy}>Sign in</Button>
		</form>
	{:else}
		<form class="space-y-4" onsubmit={submitTotp}>
			{#if useRecovery}
				<div class="space-y-2">
					<Label for="recovery">Recovery code</Label>
					<Input id="recovery" bind:value={recoveryCode} autocomplete="one-time-code" required />
				</div>
			{:else}
				<div class="space-y-2">
					<Label for="code">Authentication code</Label>
					<Input
						id="code"
						inputmode="numeric"
						bind:value={code}
						autocomplete="one-time-code"
						required
					/>
				</div>
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>Verify</Button>
			<button
				type="button"
				class="text-muted-foreground hover:text-foreground text-xs underline"
				onclick={() => {
					useRecovery = !useRecovery;
					error = null;
				}}
			>
				{useRecovery ? 'Use an authenticator code' : 'Use a recovery code instead'}
			</button>
		</form>
	{/if}
</div>
