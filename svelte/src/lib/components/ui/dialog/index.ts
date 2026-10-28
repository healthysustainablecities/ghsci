import { Dialog as DialogPrimitive } from 'bits-ui';
import Content from './dialog-content.svelte';
import Title from './dialog-title.svelte';
import Description from './dialog-description.svelte';

// A centred modal for a short task (new project, rename). Built like the app's
// AlertDialog, which is for confirmations: same card, overlay and type, plus a
// close button, because a task can be abandoned without a decision.
const Root = DialogPrimitive.Root;
const Close = DialogPrimitive.Close;

export { Root, Close, Content, Title, Description };
