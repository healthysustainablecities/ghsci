import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { memo } from 'react';

type JsonSchema = Record<string, unknown>;

export interface SettingsFormProps {
  schema: JsonSchema;
  formData: Record<string, unknown> | null;
  onChange: (payload: { formData: Record<string, unknown> }) => void;
  onSubmit?: (payload: { formData: Record<string, unknown> }) => void;
  uiSchema?: Record<string, unknown>;
  fields?: Record<string, unknown>;
  widgets?: Record<string, unknown>;
  formContext?: Record<string, unknown>;
}

function SettingsFormBase({ schema, formData, onChange, onSubmit, uiSchema, fields, widgets, formContext }: SettingsFormProps) {
  return (
    <Form
      schema={schema}
      formData={formData ?? {}}
      validator={validator}
      onChange={onChange as unknown as any}
      onSubmit={onSubmit as unknown as any}
      showErrorList={false}
      noHtml5Validate
      omitExtraData
      uiSchema={{
        'ui:submitButtonOptions': { norender: true },
        ...(uiSchema || {}),
      }}
      fields={fields as unknown as any}
      widgets={widgets as unknown as any}
      formContext={formContext as unknown as any}
    />
  );
}

const SettingsForm = memo(SettingsFormBase);
export default SettingsForm;
