import { AlertDialog as AlertDialogPrimitive } from 'bits-ui';
import Overlay from './alert-dialog-overlay.svelte';
import Content from './alert-dialog-content.svelte';
import Title from './alert-dialog-title.svelte';
import Description from './alert-dialog-description.svelte';

const Root = AlertDialogPrimitive.Root;
const Action = AlertDialogPrimitive.Action;
const Cancel = AlertDialogPrimitive.Cancel;

export { Root, Action, Cancel, Overlay, Content, Title, Description };
