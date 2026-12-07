<script lang="ts">
	// The accessibility statement, in the model the EU Web Accessibility Directive
	// sets for EN 301 549 (Commission Implementing Decision (EU) 2018/1523): its
	// compliance status, what is not accessible and why, how it was assessed, how
	// to report a barrier, and where to turn next. Public, like the sign-in page
	// (`isAuthPath`): a statement only a signed-in user can read helps nobody who
	// is locked out. Update the date, the issues and the method when they change.
	import { FEEDBACK_EMAIL } from '#lib/beta/report.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate } from '#lib/utils.js';

	const PREPARED = '2026-11-19';
	const ENFORCEMENT_URL = 'https://www.agid.gov.it/';

	const issues = [
		m.a11y_issue_map_basemap,
		m.a11y_issue_map_controls,
		m.a11y_issue_translation,
		m.a11y_issue_reports
	];
	const section = 'space-y-2';
	const heading = 'text-lg font-semibold';
	const link = 'text-primary underline underline-offset-4';
</script>

<svelte:head><title>{m.a11y_page_title()}</title></svelte:head>

<article class="mx-auto w-full max-w-2xl space-y-6 text-sm leading-relaxed">
	<header class="space-y-2">
		<h1 class="text-2xl font-bold tracking-tight">{m.a11y_title()}</h1>
		<p>{m.a11y_intro()}</p>
	</header>

	<section class={section}>
		<h2 class={heading}>{m.a11y_status_heading()}</h2>
		<p>{m.a11y_status()}</p>
	</section>

	<section class={section}>
		<h2 class={heading}>{m.a11y_content_heading()}</h2>
		<h3 class="font-medium">{m.a11y_noncompliance_heading()}</h3>
		<p>{m.a11y_map_alternatives()}</p>
		<ul class="list-disc space-y-1 pl-5">
			{#each issues as issue (issue)}
				<li>{issue()}</li>
			{/each}
		</ul>
		<h3 class="font-medium">{m.a11y_burden_heading()}</h3>
		<p>{m.a11y_burden()}</p>
		<h3 class="font-medium">{m.a11y_scope_heading()}</h3>
		<p>{m.a11y_scope()}</p>
	</section>

	<section class={section}>
		<h2 class={heading}>{m.a11y_preparation_heading()}</h2>
		<p>{m.a11y_prepared({ date: formatDate(PREPARED) })}</p>
		<p>{m.a11y_method()}</p>
	</section>

	<section class={section}>
		<h2 class={heading}>{m.a11y_feedback_heading()}</h2>
		<p>{m.a11y_feedback()}</p>
		<p><a class={link} href={`mailto:${FEEDBACK_EMAIL}`}>{FEEDBACK_EMAIL}</a></p>
	</section>

	<section class={section}>
		<h2 class={heading}>{m.a11y_enforcement_heading()}</h2>
		<p>{m.a11y_enforcement()}</p>
		<p><a class={link} href={ENFORCEMENT_URL} rel="noopener">{m.a11y_enforcement_link()}</a></p>
	</section>

	<p><a class={link} href="/">{m.a11y_back()}</a></p>
</article>
