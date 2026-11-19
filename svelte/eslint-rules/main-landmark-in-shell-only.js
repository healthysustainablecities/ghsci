// Exactly one <main> landmark per page, owned by the shell layouts. A
// component that renders its own <main> — or gives an element role="main",
// which the accessibility tree treats identically — risks
// landmark-no-duplicate-main once it is mounted inside the layout's <main>
// (see docs/architecture/18_FRONTEND_ARCHITECTURE.md § Accessibility); it
// should use a <div> or <section> instead.

const ALLOWED_FILES = ['src/routes/+layout.svelte', 'src/routes/(auth)/+layout.svelte'];

/** Whether `node` has a `role="main"` attribute whose value is a plain string,
 *  not `role={expression}`: a dynamic role isn't statically known to be "main",
 *  so it isn't flagged. */
const hasStaticMainRole = (node) =>
	node.startTag.attributes.some(
		(attribute) =>
			attribute.type === 'SvelteAttribute' &&
			attribute.key.name === 'role' &&
			attribute.value.length === 1 &&
			attribute.value[0].type === 'SvelteLiteral' &&
			attribute.value[0].value === 'main'
	);

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: {
			description: 'Disallow the main landmark (<main> or role="main") outside the shell layouts'
		},
		messages: {
			main: 'Only the shell layouts render the main landmark; use a <div> or <section>.'
		},
		schema: []
	},
	create(context) {
		const filename = context.filename.replace(/\\/g, '/');
		if (ALLOWED_FILES.some((allowed) => filename.endsWith(allowed))) return {};
		return {
			SvelteElement(node) {
				if (node.name.name === 'main' || hasStaticMainRole(node)) {
					context.report({ node, messageId: 'main' });
				}
			}
		};
	}
};
