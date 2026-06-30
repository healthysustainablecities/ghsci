// The SJSF "form bundle" for GHSCI config forms — the options every generated section passes
// to `createForm`. It renders through the shadcn-svelte (new-york) theme, i.e. the same
// bits-ui primitives the hand-built editors use, so generated and bespoke fields look
// identical. Mirrors @sjsf/form's documented `form-defaults`; this module + ConfigForm are
// the ONLY SJSF-aware code, so the engine stays swappable behind one boundary.
//
// The `components` for the theme context are imported separately by ConfigForm (from the
// `/new-york` entry) and installed via `setThemeContext` — keeping them out of this bundle is
// what avoids the documented shadcn bundle-duplication.
export { resolver } from '@sjsf/form/resolvers/basic';
export { theme } from '@sjsf/shadcn4-theme';
export { translation } from '@sjsf/form/translations/en';
export { createFormMerger as merger } from '@sjsf/form/mergers/modern';
export { createFormValidator as validator } from '@sjsf/ajv8-validator';
export { createFormIdBuilder as idBuilder } from '@sjsf/form/id-builders/modern';
