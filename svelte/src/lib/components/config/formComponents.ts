// The app components the generated forms draw with: only those the widgets in
// `formTheme` render. The theme's `/new-york` entry also carries the calendar,
// command palette, slider, switch, radio and toggle-group components of its
// optional widgets; importing it whole ships them all, since an object built
// from `import *` cannot be tree-shaken. A widget added to `formTheme` needs
// its components added here.
import type { ThemeComponents } from '@sjsf/shadcn4-theme';
import {
	Button,
	ButtonGroup,
	Checkbox,
	Field,
	FieldDescription,
	FieldError,
	FieldGroup,
	FieldLabel,
	FieldLegend,
	FieldSet,
	FieldTitle,
	Input,
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger
} from '@sjsf/shadcn4-theme/new-york';

export const components = {
	Button,
	ButtonGroup,
	Checkbox,
	Field,
	FieldDescription,
	FieldError,
	FieldGroup,
	FieldLabel,
	FieldLegend,
	FieldSet,
	FieldTitle,
	Input,
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger
} as ThemeComponents;
