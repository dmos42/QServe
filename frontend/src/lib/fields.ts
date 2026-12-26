import type { FieldColumn, JsonValue, ProtocolContent, ProtocolStep } from '../types';

const scalarTypes = new Set(['text', 'number', 'date', 'boolean', 'list']);
const fieldTypes = new Set([...scalarTypes, 'photo', 'attachment', 'table']);
const stepKeys = new Set(['key', 'type', 'labels', 'acceptance', 'requires_second_operator', 'prefill', 'options', 'columns']);
const columnKeys = new Set(['key', 'type', 'labels', 'options']);
const attachmentMediaTypes = new Set(['image/jpeg', 'image/png', 'application/pdf', 'text/csv', 'text/plain', 'application/json', 'application/xml', 'text/xml', 'application/octet-stream']);
const keyPattern = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;
const datePattern = /^\d{4}-\d{2}-\d{2}$/;

function objectValue(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Expected an object');
  return value as Record<string, unknown>;
}

function exactKeys(value: unknown, allowed: Set<string>, required: string[] = []): Record<string, unknown> {
  const item = objectValue(value);
  const keys = Object.keys(item);
  if (keys.some((key) => !allowed.has(key)) || required.some((key) => !Object.prototype.hasOwnProperty.call(item, key))) {
    throw new Error('Object keys are invalid');
  }
  return item;
}

function wellFormed(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
      index += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) return false;
  }
  return true;
}

export function validateLabels(value: unknown): void {
  const labels = exactKeys(value, new Set(['fr', 'en']), ['fr', 'en']);
  for (const language of ['fr', 'en']) {
    const label = labels[language];
    if (typeof label !== 'string' || !label.trim() || label.length > 500 || !wellFormed(label)) {
      throw new Error('French and English labels are required');
    }
  }
}

export function validateOptions(value: unknown): void {
  if (!Array.isArray(value) || value.length < 1 || value.length > 100) throw new Error('List options must contain between 1 and 100 entries');
  const values = new Set<string>();
  for (const option of value) {
    const item = exactKeys(option, new Set(['value', 'labels']), ['value', 'labels']);
    if (typeof item.value !== 'string' || !item.value || item.value.length > 200 || !wellFormed(item.value) || values.has(item.value)) {
      throw new Error('List option values must be unique, non-empty strings');
    }
    values.add(item.value);
    validateLabels(item.labels);
  }
}

export function validateColumns(value: unknown): void {
  if (!Array.isArray(value) || value.length < 1 || value.length > 50) throw new Error('Table columns must contain between 1 and 50 entries');
  const keys = new Set<string>();
  for (const column of value) {
    const item = exactKeys(column, columnKeys, ['key', 'type', 'labels']);
    if (typeof item.key !== 'string' || !keyPattern.test(item.key) || keys.has(item.key) || typeof item.type !== 'string' || !scalarTypes.has(item.type)) {
      throw new Error('Invalid table column');
    }
    keys.add(item.key);
    validateLabels(item.labels);
    if (item.type === 'list') {
      if (!Object.prototype.hasOwnProperty.call(item, 'options')) throw new Error('List columns require options');
      validateOptions(item.options);
    } else if (Object.prototype.hasOwnProperty.call(item, 'options')) throw new Error('Options are only valid for list fields');
  }
}

export function validatePrefill(value: unknown): void {
  const prefill = exactKeys(value, new Set(['source', 'field', 'attribute']), ['source', 'field']);
  const allowedFields = prefill.source === 'site' ? new Set(['code', 'name']) : new Set(['code', 'name', 'domain', 'asset_type', 'attribute']);
  if (!['asset', 'parent', 'site'].includes(String(prefill.source)) || typeof prefill.field !== 'string' || !allowedFields.has(prefill.field)) {
    throw new Error('Invalid prefill source or field');
  }
  if (prefill.field === 'attribute') {
    if (Object.keys(prefill).length !== 3 || typeof prefill.attribute !== 'string' || !prefill.attribute || prefill.attribute.length > 100 || !wellFormed(prefill.attribute)) {
      throw new Error('Attribute prefill requires an attribute name');
    }
  } else if (Object.keys(prefill).length !== 2) throw new Error('Unexpected prefill keys');
}

export function validateReportConfig(value: unknown): void {
  const report = exactKeys(value, new Set(['title', 'introduction']), ['title', 'introduction']);
  validateLabels(report.title);
  validateLabels(report.introduction);
}

export function validateStepDefinition(value: unknown, column = false): void {
  const item = exactKeys(value, column ? columnKeys : stepKeys, ['key', 'type', 'labels']);
  if (typeof item.key !== 'string' || !keyPattern.test(item.key)) throw new Error('Invalid step key');
  if (typeof item.type !== 'string' || !(column ? scalarTypes : fieldTypes).has(item.type)) throw new Error('Unsupported field type');
  validateLabels(item.labels);
  if (item.type === 'list') {
    if (!Object.prototype.hasOwnProperty.call(item, 'options')) throw new Error('List fields require options');
    validateOptions(item.options);
  } else if (Object.prototype.hasOwnProperty.call(item, 'options')) throw new Error('Options are only valid for list fields');
  if (!column && item.type === 'table') {
    if (!Object.prototype.hasOwnProperty.call(item, 'columns')) throw new Error('Table fields require columns');
    validateColumns(item.columns);
  } else if (Object.prototype.hasOwnProperty.call(item, 'columns')) throw new Error('Columns are only valid for table fields');
  if (!column) {
    if (Object.prototype.hasOwnProperty.call(item, 'prefill')) validatePrefill(item.prefill);
    if (Object.prototype.hasOwnProperty.call(item, 'requires_second_operator') && typeof item.requires_second_operator !== 'boolean') {
      throw new Error('requires_second_operator must be boolean');
    }
  }
}

export function validateProtocolContent(value: unknown): asserts value is ProtocolContent {
  const content = exactKeys(value, new Set(['steps', 'instrument_policy', 'execution_order', 'report']), ['steps']);
  if (!Array.isArray(content.steps) || content.steps.length < 1 || content.steps.length > 200) {
    throw new Error('Between 1 and 200 steps are required');
  }
  if (Object.prototype.hasOwnProperty.call(content, 'execution_order') && !['free', 'sequential'].includes(String(content.execution_order))) {
    throw new Error('Invalid execution order');
  }
  if (Object.prototype.hasOwnProperty.call(content, 'instrument_policy') && !['block', 'warning'].includes(String(content.instrument_policy))) {
    throw new Error('Invalid instrument policy');
  }
  if (Object.prototype.hasOwnProperty.call(content, 'report')) validateReportConfig(content.report);
  const keys = new Set<string>();
  for (const step of content.steps) {
    validateStepDefinition(step);
    const item = step as ProtocolStep;
    if (keys.has(item.key)) throw new Error('Step keys must be unique');
    keys.add(item.key);
  }
}

function validateNumber(value: unknown): void {
  if (typeof value !== 'number' || !Number.isFinite(value) || Math.abs(value) > Number.MAX_SAFE_INTEGER) {
    throw new Error('Numeric value outside the safe range');
  }
}

function validDate(value: unknown): boolean {
  if (typeof value !== 'string' || !datePattern.test(value)) return false;
  const year = Number(value.slice(0, 4));
  if (year < 1) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

function validateScalar(step: ProtocolStep | FieldColumn, value: JsonValue): void {
  switch (step.type) {
    case 'text':
      if (typeof value !== 'string' || value.length > 10_000 || !wellFormed(value)) throw new Error('Text value required');
      break;
    case 'number': validateNumber(value); break;
    case 'date': if (!validDate(value)) throw new Error('Invalid calendar date'); break;
    case 'boolean': if (typeof value !== 'boolean') throw new Error('Boolean value required'); break;
    case 'list': {
      if (typeof value !== 'string') throw new Error('List value must be a string');
      const allowed = new Set(step.options?.map((option) => option.value) ?? []);
      if (!allowed.has(value)) throw new Error('List value is not an allowed option');
      break;
    }
    default: throw new Error('Unsupported scalar field');
  }
}

function validateAttachmentMetadata(step: ProtocolStep, value: JsonValue): void {
  const metadata = exactKeys(value, new Set(['name', 'media_type', 'size']), ['name', 'media_type', 'size']);
  if (typeof metadata.name !== 'string' || !metadata.name || metadata.name.length > 255 || !wellFormed(metadata.name) || [...metadata.name].some((character) => (character.codePointAt(0) ?? 0) < 32)) {
    throw new Error('Invalid attachment name');
  }
  if (typeof metadata.media_type !== 'string' || !attachmentMediaTypes.has(metadata.media_type)) throw new Error('Unsupported attachment media type');
  if (step.type === 'photo' && !['image/jpeg', 'image/png'].includes(metadata.media_type)) throw new Error('Photo must be JPEG or PNG');
  if (typeof metadata.size !== 'number' || !Number.isInteger(metadata.size) || metadata.size < 1 || metadata.size > 25 * 1024 * 1024) {
    throw new Error('Invalid attachment size');
  }
}

export function validateFieldValue(step: ProtocolStep | FieldColumn, value: JsonValue, allowNull = false): void {
  if (value === null) {
    if (allowNull) return;
    throw new Error('A value is required');
  }
  if (scalarTypes.has(step.type)) {
    validateScalar(step, value);
    return;
  }
  if (step.type === 'photo' || step.type === 'attachment') {
    if (!('columns' in step)) validateAttachmentMetadata(step, value);
    return;
  }
  if (step.type === 'table' && 'columns' in step) {
    if (!Array.isArray(value) || value.length < 1 || value.length > 100) throw new Error('Table value must contain between 1 and 100 rows');
    const expected = new Set(step.columns?.map((column) => column.key) ?? []);
    for (const row of value) {
      const item = objectValue(row);
      if (Object.keys(item).length !== expected.size || [...expected].some((key) => !Object.prototype.hasOwnProperty.call(item, key))) {
        throw new Error('Table row keys do not match the columns');
      }
      for (const column of step.columns ?? []) validateScalar(column, item[column.key] as JsonValue);
    }
    return;
  }
  throw new Error('Unsupported field type');
}
