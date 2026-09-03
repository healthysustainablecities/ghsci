import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
import Trigger from './dropdown-menu-trigger.svelte';
import Content from './dropdown-menu-content.svelte';
import Item from './dropdown-menu-item.svelte';

// Root and Group carry no styling decision, so they are re-exported straight
// from bits-ui rather than wrapped in a file that would only forward props.
// No Separator: a destructive item is marked by colour and guarded by its
// confirmation, and a rule between three items is furniture.
const Root = DropdownMenuPrimitive.Root;
const Group = DropdownMenuPrimitive.Group;
const RadioGroup = DropdownMenuPrimitive.RadioGroup;
const RadioItem = DropdownMenuPrimitive.RadioItem;
const Separator = DropdownMenuPrimitive.Separator;

export {
	Root,
	Group,
	Trigger,
	Content,
	Item,
	RadioGroup,
	RadioItem,
	Separator,
	//
	Root as DropdownMenu,
	Group as DropdownMenuGroup,
	Trigger as DropdownMenuTrigger,
	Content as DropdownMenuContent,
	Item as DropdownMenuItem,
	RadioGroup as DropdownMenuRadioGroup,
	RadioItem as DropdownMenuRadioItem,
	Separator as DropdownMenuSeparator
};
