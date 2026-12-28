<script lang="ts">
	// `/admin` IS the users section rather than a redirect to it: an address that
	// bounces is one the browser's back button gets stuck on.
	import UsersPanel from '#lib/components/admin/UsersPanel.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.admin_users() })}</title>
</svelte:head>

<UsersPanel />
