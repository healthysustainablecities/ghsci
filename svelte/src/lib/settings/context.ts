import { createContext } from 'svelte';
import type { JsonSchema } from './schema.js';

/** The schema of the settings, which a Settings page reads before it draws a row. */
export const [settingsSchema, setSettingsSchema] = createContext<() => JsonSchema>();
