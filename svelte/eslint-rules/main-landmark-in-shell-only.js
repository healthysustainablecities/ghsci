// Exactly one <main> per page, owned by the shell layouts. A component that
// renders its own <main> risks landmark-no-duplicate-main once it is mounted
// inside the layout's <main> (see docs/architecture/18_FRONTEND_ARCHITECTURE.md
// § Accessibility); it should use a <div> or <section> instead.

const ALLOWED_FILES = new Set(['src/routes/+layout.svelte', 'src/routes/(auth)/+layout.svelte']);

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: { description: 'Disallow <main> outside the shell layouts' },
		messages: {
			main: 'Only the shell layouts render <main>; use a <div> or <section>.'
		},
		schema: []
	},
	create(context) {
		const filename = context.filename.replace(/\\/g, '/');
		if ([...ALLOWED_FILES].some((allowed) => filename.endsWith(allowed))) return {};
		return {
			SvelteElement(node) {
				if (node.name.name === 'main') {
					context.report({ node, messageId: 'main' });
				}
			}
		};
	}
};
