<script lang="ts">
	// `/admin` IS the users section rather than a redirect to it: an address that
	// bounces is one the browser's back button gets stuck on.
	import UsersPanel from '#lib/components/admin/UsersPanel.svelte';
</script>

<UsersPanel />
