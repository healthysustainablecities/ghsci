// Every tailwind-variants component in the app renders the classes the full build
// of `tv` gives it. The app's own `tv` (`#lib/utils.js`) is the lite build merged
// through `cn`, the app's one tailwind-merge: the full build carries a merge of its
// own, a second copy of tailwind-merge on every page.
import { tv as fullTv } from 'tailwind-variants';
import { tv as liteTv } from 'tailwind-variants/lite';
import { describe, expect, test } from 'vitest';
import { badgeVariants } from './badge/badge.svelte';
import { buttonVariants } from './button/button.svelte';
import { inlineMessageVariants } from './inline-message/InlineMessage.svelte';

const COMPONENTS = {
	'badge/badge.svelte': badgeVariants,
	'button/button.svelte': buttonVariants,
	'inline-message/InlineMessage.svelte': inlineMessageVariants
};

type Component = (typeof COMPONENTS)[keyof typeof COMPONENTS];
type Props = Record<string, string | undefined>;
type Slots = Record<string, (props?: Props) => string | undefined>;
type Render = (props?: Props) => string | undefined | Slots;

/** The component's own configuration, as `tv` keeps it on the component. A
 *  component without slots keeps an empty `slots`, which `tv` reads as one slot. */
function configOf(component: Component) {
	const { base, slots, variants, defaultVariants, compoundVariants, compoundSlots } = component;
	const slotted = Object.keys(slots ?? {}).length > 0;
	return {
		base,
		variants,
		defaultVariants,
		compoundVariants,
		...(slotted ? { slots, compoundSlots } : {})
	};
}

/** Every combination of the component's variants, each one also left unset, and
 *  each with a caller's class that conflicts with the component's own. */
function propsOf(component: Component): Props[] {
	const variants = component.variants as Record<string, Record<string, unknown>>;
	const combinations = Object.entries(variants).reduce<Props[]>(
		(all, [name, values]) =>
			all.flatMap((props) =>
				[undefined, ...Object.keys(values)].map((value) => ({ ...props, [name]: value }))
			),
		[{}]
	);
	return combinations.flatMap((props) => [props, { ...props, class: 'h-12 px-0 text-red-600' }]);
}

/** What a render gives, slot by slot: one string, or each slot's. */
function classesOf(render: Render, props: Props): Record<string, string | undefined> {
	const result = render(props);
	if (typeof result !== 'object') return { '': result };
	return Object.fromEntries(Object.entries(result).map(([slot, classes]) => [slot, classes()]));
}

describe.each(Object.entries(COMPONENTS))('%s', (_, component) => {
	const full = fullTv(configOf(component) as never) as unknown as Render;

	test('renders what the full tailwind-variants renders, for every variant', () => {
		for (const props of propsOf(component)) {
			expect(classesOf(component as unknown as Render, props), JSON.stringify(props)).toEqual(
				classesOf(full, props)
			);
		}
	});
});

test('without the merge, the lite build alone would render other classes', () => {
	const lite = liteTv(configOf(buttonVariants) as never) as unknown as Render;
	const full = fullTv(configOf(buttonVariants) as never) as unknown as Render;
	const props = { size: 'sm', class: 'h-12' };
	expect(classesOf(lite, props)).not.toEqual(classesOf(full, props));
});

test('every component built with tv is checked here', () => {
	const sources = import.meta.glob<string>('/src/**/*.svelte', {
		query: '?raw',
		import: 'default',
		eager: true
	});
	const users = Object.entries(sources)
		.filter(([, source]) => /\btv\(\{/.test(source))
		.map(([path]) => path.replace('/src/lib/components/ui/', ''));
	expect(users.sort()).toEqual(Object.keys(COMPONENTS).sort());
});
