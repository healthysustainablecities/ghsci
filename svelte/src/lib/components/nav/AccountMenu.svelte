<script lang="ts">
	// The signed-in user's menu (21_MULTI_USER.md §9.3): identity, an admin link
	// for administrators, and sign-out. Shown only when authenticated — in
	// `disabled`-mode deployments the auth store stays anonymous and this renders
	// nothing, so the legacy shared UI is unchanged.
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { goto } from '$app/navigation';
	import {
		Check,
		CircleUser,
		LogOut,
		Monitor,
		Moon,
		ScrollText,
		ShieldCheck,
		Sun
	} from '@lucide/svelte';
	import { api } from '#lib/api/client.js';
	import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { themeStore, type ThemeMode } from '#lib/stores/theme.svelte.js';
	import { problemMessage } from '#lib/api/submit.js';
	import * as m from '#lib/paraglide/messages.js';
	import { toast } from 'svelte-sonner';

	let signingOut = $state(false);

	// The theme switch for a signed-in user. Preferences has one only where there
	// are no accounts, so no account menu.
	const THEMES = [
		{ value: 'light', label: m.theme_light(), icon: Sun },
		{ value: 'dark', label: m.theme_dark(), icon: Moon },
		{ value: 'system', label: m.theme_system(), icon: Monitor }
	] as const;

	async function signOut() {
		if (signingOut) return;
		signingOut = true;
		try {
			const { error, response } = await api.POST('/api/v1/auth/logout', {});
			if (error || response.status !== 204) {
				toast.error(problemMessage(error, m.account_sign_out_failed()));
				return;
			}
			authStore.clear();
			// Explicitly, because this is a client-side navigation: module state
			// survives `goto`, and any invitation link still in the panel is a live
			// credential that the next person at this keyboard must not inherit. A
			// session EXPIRY needs no equivalent — that path does a full page load.
			issuedInvites.clear();
			await goto('/login');
		} catch (error) {
			toast.error(problemMessage(error, m.account_sign_out_failed()));
		} finally {
			signingOut = false;
		}
	}
</script>

{#if authStore.phase === 'authenticated' && authStore.user}
	<DropdownMenu.Root>
		<DropdownMenu.Trigger
			aria-label={m.account_label()}
			title={authStore.user.email}
			class="text-muted-foreground hover:bg-accent hover:text-accent-foreground inline-flex size-7 items-center justify-center rounded-md touch-area pointer-coarse:min-h-7 pointer-coarse:min-w-7"
		>
			<CircleUser class="size-4" />
		</DropdownMenu.Trigger>
		<DropdownMenu.Content
			align="end"
			sideOffset={6}
			class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-hidden"
		>
			<div class="text-muted-foreground px-2 py-1.5 text-xs">
				<div class="text-foreground truncate font-medium">{authStore.user.email}</div>
				<div>
					{authStore.user.role === 'admin' ? m.account_role_admin() : m.account_role_member()}
				</div>
			</div>
			<DropdownMenu.Separator />
			{#if authStore.isAdmin}
				<DropdownMenu.Item
					onSelect={() => goto('/admin')}
					class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
				>
					<ShieldCheck class="size-3.5" />
					<span>{m.account_administration()}</span>
				</DropdownMenu.Item>
			{/if}
			<!-- What the app keeps about the person holding this menu, and why. The
				 same page the request-access form links for people with no account. -->
			<DropdownMenu.Item
				onSelect={() => goto('/privacy')}
				class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
			>
				<ScrollText class="size-3.5" />
				<span>{m.account_privacy()}</span>
			</DropdownMenu.Item>
			<DropdownMenu.Separator />
			<DropdownMenu.RadioGroup
				value={themeStore.mode}
				onValueChange={(v) => themeStore.setMode(v as ThemeMode)}
			>
				<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1.5 text-xs">
					{m.theme_title()}
				</DropdownMenu.GroupHeading>
				{#each THEMES as theme (theme.value)}
					{@const Icon = theme.icon}
					<DropdownMenu.RadioItem
						value={theme.value}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						{#snippet children({ checked })}
							<Icon class="size-3.5" aria-hidden="true" />
							<span>{theme.label}</span>
							{#if checked}
								<Check class="ml-auto size-3.5" />
							{/if}
						{/snippet}
					</DropdownMenu.RadioItem>
				{/each}
			</DropdownMenu.RadioGroup>
			<DropdownMenu.Separator />
			<DropdownMenu.Item
				onSelect={signOut}
				disabled={signingOut}
				class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
			>
				<LogOut class="size-3.5" />
				<span>{signingOut ? m.account_signing_out() : m.account_sign_out()}</span>
			</DropdownMenu.Item>
		</DropdownMenu.Content>
	</DropdownMenu.Root>
{/if}
