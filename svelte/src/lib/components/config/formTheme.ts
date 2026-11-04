// The SJSF "form bundle" for GHSCI config forms — the options every generated section passes
// to `createForm`. It renders through the shadcn-svelte (new-york) theme, i.e. the same
// bits-ui primitives the hand-built editors use, so generated and bespoke fields look
// identical. Mirrors @sjsf/form's documented `form-defaults`; this module + ConfigForm are
// the ONLY SJSF-aware code, so the engine stays swappable behind one boundary.
//
// The `components` for the theme context are imported separately by ConfigForm (from the
// `/new-york` entry) and installed via `setThemeContext` — keeping them out of this bundle is
// what avoids the documented shadcn bundle-duplication.
import '@sjsf/form/fields/extra/enum-include';

export { resolver } from '@sjsf/form/resolvers/basic';
export { theme } from '@sjsf/shadcn4-theme';
export { translation } from '@sjsf/form/translations/en';
export { createFormMerger as merger } from '@sjsf/form/mergers/modern';
// cfworker, not ajv8: ajv compiles schemas with `new Function`, which this app's CSP
// (`script-src 'self'`) blocks. Nothing exercises it yet — SJSF only calls the validator
// for oneOf/anyOf matching and if/then/else resolution, which no generated section uses
// — so this is preventive. Draft-for-draft equivalent: the ajv8 adapter used ajv's
// draft-07 entry, and cfworker's default factory is `Validator(schema, '7', false)`.
export { createFormValidator as validator } from '@sjsf/cfworker-validator';
export { createFormIdBuilder as idBuilder } from '@sjsf/form/id-builders/modern';
