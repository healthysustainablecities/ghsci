// The no-px-font-size lint rule (eslint-rules/no-px-font-size.js): run with
// `node --test 'scripts/*.test.mjs'`, as CI does.
import { RuleTester } from 'eslint';
import svelteParser from 'svelte-eslint-parser';
import noPxFontSize from '../eslint-rules/no-px-font-size.js';

const tester = new RuleTester({ languageOptions: { parser: svelteParser } });

tester.run('no-px-font-size', noPxFontSize, {
	valid: [
		{ code: '<span class="text-2xs">x</span>' },
		{ code: '<span class="text-[0.8125rem]">x</span>' },
		{ code: '<span class="size-[18px]">x</span>' },
		{ code: '<span class="text-[0.75rem]/[1.4] text-[length:var(--x)]">x</span>' },
		{ code: '<style>p { font-size: 0.75rem }</style>' },
		{ code: '<style>p { font-family: Arial }</style>' },
		{ code: '<span class="[color:red]">x</span>' }
	],
	invalid: [
		{ code: '<span class="text-[11px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<span class="md:text-[10.5px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<span class="!text-[11px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<span class="text-[length:11px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<span class="text-[11px]/[1.4]">x</span>', errors: [{ messageId: 'px' }] },
		{
			code: '<script>const c = cn("text-[9px]");</script>',
			errors: [{ messageId: 'px' }]
		},
		{ code: '<style>p { font-size: 12px }</style>', errors: [{ messageId: 'px' }] },
		// No leading digit: `.5px` is as fixed a size as `0.5px`.
		{ code: '<span class="text-[.5px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<style>p { font-size: .5px }</style>', errors: [{ messageId: 'px' }] },
		// The arbitrary-property class token, not the `text-[…]` utility.
		{ code: '<span class="[font-size:12px]">x</span>', errors: [{ messageId: 'px' }] },
		{ code: '<span class="md:[font-size:12px]">x</span>', errors: [{ messageId: 'px' }] },
		// The `font` shorthand buries the size among style/variant/weight/family.
		{ code: '<style>p { font: 12px/1.2 sans-serif }</style>', errors: [{ messageId: 'px' }] },
		{
			code: '<style>p { font: italic bold 12px/1.2 sans-serif }</style>',
			errors: [{ messageId: 'px' }]
		}
	]
});
