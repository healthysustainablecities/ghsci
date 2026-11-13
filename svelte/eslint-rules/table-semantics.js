// A <th> with no `scope` leaves a screen reader to guess whether it heads a
// column or a row; a <table> with no accessible name is an anonymous region
// in the landmark list. See docs/architecture/18_FRONTEND_ARCHITECTURE.md §
// Accessibility.

const NAME_ATTRIBUTES = new Set(['aria-label', 'aria-labelledby']);
const SCOPE_ATTRIBUTE = new Set(['scope']);

const hasAttribute = (node, names) =>
	node.startTag.attributes.some(
		(attribute) =>
			(attribute.type === 'SvelteAttribute' || attribute.type === 'SvelteShorthandAttribute') &&
			names.has(attribute.key.name)
	);

const hasCaptionChild = (node) =>
	node.children.some((child) => child.type === 'SvelteElement' && child.name.name === 'caption');

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: { description: 'Require scope on every <th> and a name on every <table>' },
		messages: {
			scope: 'Every <th> needs scope="col", "row", "colgroup" or "rowgroup".',
			name: 'Name every <table> with a <caption>, aria-label or aria-labelledby.'
		},
		schema: []
	},
	create(context) {
		return {
			SvelteElement(node) {
				if (node.name.name === 'th' && !hasAttribute(node, SCOPE_ATTRIBUTE)) {
					context.report({ node, messageId: 'scope' });
				}
				if (
					node.name.name === 'table' &&
					!hasAttribute(node, NAME_ATTRIBUTES) &&
					!hasCaptionChild(node)
				) {
					context.report({ node, messageId: 'name' });
				}
			}
		};
	}
};
