import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
import Trigger from './dropdown-menu-trigger.svelte';
import Content from './dropdown-menu-content.svelte';
import Item from './dropdown-menu-item.svelte';
import Separator from './dropdown-menu-separator.svelte';

// These carry no styling decision, so they are re-exported straight from bits-ui
// rather than wrapped in a file that would only forward props. A GroupHeading
// inside a group names it (bits-ui wires `aria-labelledby`).
const Root = DropdownMenuPrimitive.Root;
const Group = DropdownMenuPrimitive.Group;
const GroupHeading = DropdownMenuPrimitive.GroupHeading;
const RadioGroup = DropdownMenuPrimitive.RadioGroup;
const RadioItem = DropdownMenuPrimitive.RadioItem;

export {
	Root,
	Group,
	GroupHeading,
	Trigger,
	Content,
	Item,
	RadioGroup,
	RadioItem,
	Separator,
	//
	Root as DropdownMenu,
	Group as DropdownMenuGroup,
	GroupHeading as DropdownMenuGroupHeading,
	Trigger as DropdownMenuTrigger,
	Content as DropdownMenuContent,
	Item as DropdownMenuItem,
	RadioGroup as DropdownMenuRadioGroup,
	RadioItem as DropdownMenuRadioItem,
	Separator as DropdownMenuSeparator
};
