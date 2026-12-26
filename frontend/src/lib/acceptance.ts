import type { AcceptanceRule, JsonValue } from '../types';

type Token = { kind: 'number' | 'string' | 'name' | 'operator' | 'left' | 'right' | 'comma'; value: string };

function tokenize(expression: string): Token[] {
  if (expression.length > 500) throw new Error('Expression too long');
  const tokens: Token[] = [];
  let index = 0;
  while (index < expression.length) {
    const rest = expression.slice(index);
    const whitespace = rest.match(/^[ \t]+/);
    if (whitespace) { index += whitespace[0].length; continue; }
    const number = rest.match(/^(?:(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?)|(?:\.\d(?:_?\d)*))(?:[eE][+-]?\d(?:_?\d)*)?/);
    if (number) { tokens.push({ kind: 'number', value: number[0] }); index += number[0].length; continue; }
    const string = rest.match(/^(?:"(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*')/);
    if (string) { tokens.push({ kind: 'string', value: string[0] }); index += string[0].length; continue; }
    const name = rest.match(/^[A-Za-z_][A-Za-z0-9_]*/);
    if (name) { tokens.push({ kind: 'name', value: name[0] }); index += name[0].length; continue; }
    const operator = rest.match(/^(>=|<=|==|!=|>|<|\+|-|\*|\/|%)/);
    if (operator) { tokens.push({ kind: 'operator', value: operator[0] }); index += operator[0].length; continue; }
    if (rest[0] === '(') { tokens.push({ kind: 'left', value: '(' }); index += 1; continue; }
    if (rest[0] === ')') { tokens.push({ kind: 'right', value: ')' }); index += 1; continue; }
    if (rest[0] === ',') { tokens.push({ kind: 'comma', value: ',' }); index += 1; continue; }
    throw new Error('Invalid expression token');
  }
  if (tokens.length > 200) throw new Error('Expression has too many tokens');
  return tokens;
}

function assertWellFormed(value: string): void {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) throw new Error('Unpaired Unicode surrogate');
      index += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      throw new Error('Unpaired Unicode surrogate');
    }
  }
}

function quotedString(raw: string): string {
  const simple: Record<string, string> = {
    a: '\x07', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v',
    '\\': '\\', "'": "'", '"': '"',
  };
  const lengths: Record<string, number> = { x: 2, u: 4, U: 8 };
  let result = '';
  for (let index = 1; index < raw.length - 1; index += 1) {
    const char = raw[index];
    if (char !== '\\') {
      result += char;
      continue;
    }
    index += 1;
    const escaped = raw[index];
    if (!escaped) throw new Error('Invalid string escape');
    if (escaped === 'N') throw new Error('Named Unicode escapes are not supported');
    if (escaped in simple) {
      result += simple[escaped];
      continue;
    }
    if (/[0-7]/.test(escaped)) {
      let digits = escaped;
      while (digits.length < 3 && /[0-7]/.test(raw[index + 1] ?? '')) {
        index += 1;
        digits += raw[index];
      }
      const codePoint = Number.parseInt(digits, 8);
      if (codePoint > 255) throw new Error('Octal string escape outside the byte range');
      result += String.fromCharCode(codePoint);
      continue;
    }
    const length = lengths[escaped];
    if (length) {
      const hex = raw.slice(index + 1, index + 1 + length);
      if (hex.length !== length || !/^[0-9a-fA-F]+$/.test(hex)) throw new Error('Invalid string escape');
      index += length;
      result += String.fromCodePoint(Number.parseInt(hex, 16));
      continue;
    }
    throw new Error('Unsupported string escape');
  }
  assertWellFormed(result);
  return result;
}

function numeric(value: JsonValue): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error('Numeric value required');
  if (Math.abs(value) > Number.MAX_SAFE_INTEGER) throw new Error('Numeric magnitude outside the safe range');
  return value;
}

function truthy(value: JsonValue): boolean {
  if (value === null || value === false) return false;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string' || Array.isArray(value)) return value.length > 0;
  if (typeof value === 'object') return Object.keys(value).length > 0;
  return true;
}

function equivalent(left: JsonValue, right: JsonValue): boolean {
  if (typeof left !== typeof right) return false;
  if (left === null || right === null) return left === right;
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
    return left.every((item, index) => equivalent(item, right[index]));
  }
  if (typeof left === 'object' && typeof right === 'object') {
    const leftKeys = Object.keys(left);
    const rightKeys = Object.keys(right);
    return leftKeys.length === rightKeys.length
      && leftKeys.every((key) => Object.prototype.hasOwnProperty.call(right, key) && equivalent(left[key], right[key]));
  }
  return left === right;
}

function roundRatio(numerator: bigint, denominator: bigint): bigint {
  const quotient = numerator / denominator;
  const remainder = numerator % denominator;
  const twice = remainder * 2n;
  return twice > denominator || (twice === denominator && quotient % 2n === 1n) ? quotient + 1n : quotient;
}

function exactRatio(value: number): { numerator: bigint; denominator: bigint } {
  const buffer = new ArrayBuffer(8);
  const view = new DataView(buffer);
  view.setFloat64(0, Math.abs(value), false);
  const bits = view.getBigUint64(0, false);
  const exponent = Number((bits >> 52n) & 0x7ffn);
  const fraction = bits & ((1n << 52n) - 1n);
  const mantissa = exponent === 0 ? fraction : (1n << 52n) | fraction;
  const shift = exponent === 0 ? -1074 : exponent - 1023 - 52;
  return shift >= 0
    ? { numerator: mantissa << BigInt(shift), denominator: 1n }
    : { numerator: mantissa, denominator: 1n << BigInt(-shift) };
}

function bitLength(value: bigint): number {
  return value.toString(2).length;
}

function ratioToNumber(numerator: bigint, denominator: bigint): number {
  if (numerator === 0n) return 0;
  let exponent = bitLength(numerator) - bitLength(denominator);
  if (exponent >= 0) {
    if (numerator < (denominator << BigInt(exponent))) exponent -= 1;
  } else if ((numerator << BigInt(-exponent)) < denominator) {
    exponent -= 1;
  }
  if (exponent < -1022) {
    const subnormal = roundRatio(numerator << 1074n, denominator);
    return Number(subnormal) * 2 ** -1074;
  }
  const shift = 52 - exponent;
  const scaledNumerator = shift >= 0 ? numerator << BigInt(shift) : numerator;
  const scaledDenominator = shift >= 0 ? denominator : denominator << BigInt(-shift);
  let significand = scaledNumerator / scaledDenominator;
  const remainder = scaledNumerator % scaledDenominator;
  const twice = remainder * 2n;
  if (twice > scaledDenominator || (twice === scaledDenominator && significand % 2n === 1n)) significand += 1n;
  if (significand === 1n << 53n) {
    significand >>= 1n;
    exponent += 1;
  }
  return Number(significand) * 2 ** (exponent - 52);
}

function pythonRound(value: number, digits?: number): number {
  if (digits !== undefined && !Number.isInteger(digits)) throw new Error('Round digits must be an integer');
  if (digits !== undefined && Math.abs(digits) > 308) throw new Error('Round digits out of range');
  const ratio = exactRatio(value);
  const places = digits ?? 0;
  const factor = 10n ** BigInt(Math.abs(places));
  const numerator = places >= 0
    ? roundRatio(ratio.numerator * factor, ratio.denominator)
    : roundRatio(ratio.numerator, ratio.denominator * factor) * factor;
  const denominator = places >= 0 ? factor : 1n;
  const result = (value < 0 ? -1 : 1) * ratioToNumber(numerator, denominator);
  if (!Number.isFinite(result)) throw new Error('Non-finite result');
  return result;
}

function divide(left: number, right: number): number {
  if (right === 0) throw new Error('Division by zero');
  const result = left / right;
  if (!Number.isFinite(result)) throw new Error('Non-finite result');
  return result;
}

function modulo(left: number, right: number): number {
  if (right === 0) throw new Error('Modulo by zero');
  let result = left % right;
  if (result !== 0 && (result < 0) !== (right < 0)) result += right;
  if (result === 0) return right < 0 ? -0 : 0;
  if (!Number.isFinite(result)) throw new Error('Non-finite result');
  return result;
}

class Parser {
  private index = 0;
  private evaluating = true;
  constructor(private readonly tokens: Token[], private readonly value: JsonValue) {}

  parse(): JsonValue {
    const result = this.parseOr();
    if (this.index !== this.tokens.length) throw new Error('Unexpected token');
    return result;
  }

  private peek(value?: string): boolean {
    const token = this.tokens[this.index];
    return token !== undefined && (value === undefined || token.value === value);
  }

  private take(value?: string): Token {
    const token = this.tokens[this.index];
    if (!token || (value !== undefined && token.value !== value)) throw new Error('Unexpected token');
    this.index += 1;
    return token;
  }

  private number(value: JsonValue): number {
    return this.evaluating ? numeric(value) : 0;
  }

  private skipEvaluation(parse: () => JsonValue): JsonValue {
    const previous = this.evaluating;
    this.evaluating = false;
    try {
      return parse();
    } finally {
      this.evaluating = previous;
    }
  }

  private parseOr(): JsonValue {
    let left = this.parseAnd();
    while (this.peek('or')) {
      this.take();
      if (truthy(left)) {
        this.skipEvaluation(() => this.parseAnd());
        left = true;
      } else {
        left = truthy(this.parseAnd());
      }
    }
    return left;
  }

  private parseAnd(): JsonValue {
    let left = this.parseNot();
    while (this.peek('and')) {
      this.take();
      if (truthy(left)) {
        left = truthy(this.parseNot());
      } else {
        this.skipEvaluation(() => this.parseNot());
        left = false;
      }
    }
    return left;
  }

  private parseNot(): JsonValue {
    if (this.peek('not')) { this.take(); return !truthy(this.parseNot()); }
    return this.parseComparison();
  }

  private parseComparison(): JsonValue {
    const left = this.parseAdditive();
    const token = this.tokens[this.index];
    if (!token || token.kind !== 'operator' || !['>', '<', '>=', '<=', '==', '!='].includes(token.value)) return left;
    this.take();
    const right = this.parseAdditive();
    switch (token.value) {
      case '>': return this.number(left) > this.number(right);
      case '<': return this.number(left) < this.number(right);
      case '>=': return this.number(left) >= this.number(right);
      case '<=': return this.number(left) <= this.number(right);
      case '==': return equivalent(left, right);
      case '!=': return !equivalent(left, right);
      default: throw new Error('Unsupported comparison');
    }
  }

  private parseAdditive(): JsonValue {
    let left = this.parseMultiplicative();
    while (this.peek('+') || this.peek('-')) {
      const operator = this.take().value;
      const right = this.parseMultiplicative();
      const result = operator === '+' ? this.number(left) + this.number(right) : this.number(left) - this.number(right);
      left = this.number(result);
    }
    return left;
  }

  private parseMultiplicative(): JsonValue {
    let left = this.parseUnary();
    while (this.peek('*') || this.peek('/') || this.peek('%')) {
      const operator = this.take().value;
      const right = this.parseUnary();
      if (operator === '*') left = this.number(this.number(left) * this.number(right));
      if (operator === '/') left = this.evaluating ? this.number(divide(this.number(left), this.number(right))) : 0;
      if (operator === '%') left = this.evaluating ? this.number(modulo(this.number(left), this.number(right))) : 0;
    }
    return left;
  }

  private parseUnary(): JsonValue {
    if (this.peek('-')) { this.take(); return -this.number(this.parseUnary()); }
    if (this.peek('+')) { this.take(); return this.number(this.parseUnary()); }
    return this.parsePrimary();
  }

  private parsePrimary(): JsonValue {
    const token = this.take();
    if (token.kind === 'number') {
      if (!this.evaluating) return 0;
      return this.number(Number(token.value.replaceAll('_', '')));
    }
    if (token.kind === 'string') return quotedString(token.value);
    if (token.kind === 'left') {
      const value = this.parseOr();
      this.take(')');
      return value;
    }
    if (token.kind !== 'name') throw new Error('Expected value');
    if (this.peek('(')) {
      this.take();
      const args: JsonValue[] = [];
      if (!this.peek(')')) {
        args.push(this.parseOr());
        while (this.peek(',')) { this.take(); args.push(this.parseOr()); }
      }
      this.take(')');
      if (!this.evaluating) return 0;
      if (!['abs', 'min', 'max', 'round'].includes(token.value)) throw new Error('Unknown name');
      if (args.length > 2) throw new Error('Too many arguments');
      const numbers = args.map((item) => this.number(item));
      if (token.value === 'abs') {
        if (numbers.length !== 1) throw new Error('abs expects one argument');
        return this.number(Math.abs(numbers[0]));
      }
      if (token.value === 'min' || token.value === 'max') {
        if (numbers.length === 0) throw new Error('Function expects an argument');
        return this.number(token.value === 'min' ? Math.min(...numbers) : Math.max(...numbers));
      }
      if (numbers.length === 0) throw new Error('round expects an argument');
      return this.number(pythonRound(numbers[0], numbers[1]));
    }
    if (token.value === 'value') return this.evaluating ? this.value : null;
    if (['true', 'false', 'True', 'False'].includes(token.value)) {
      return this.evaluating ? ['true', 'True'].includes(token.value) : false;
    }
    if (!this.evaluating) return null;
    throw new Error('Unknown name');
  }
}

export function evaluateExpression(expression: string, value: JsonValue): JsonValue {
  if (!expression.trim() || /[\r\n]/.test(expression)) throw new Error('Expression must be a single non-empty line');
  return new Parser(tokenize(expression), value).parse();
}

export function validateExpression(expression: string): void {
  evaluateExpression(expression, 1);
}

function requireExactKeys(rule: AcceptanceRule, expected: string[]): void {
  const keys = Object.keys(rule);
  if (keys.length !== expected.length || expected.some((key) => !Object.prototype.hasOwnProperty.call(rule, key))) {
    throw new Error(`Acceptance rule requires exactly: ${expected.join(', ')}`);
  }
}

export function validateAcceptanceRule(rule: AcceptanceRule): void {
  if (!rule || typeof rule !== 'object' || Array.isArray(rule)) throw new Error('Acceptance rule must be an object');
  if (Object.prototype.hasOwnProperty.call(rule, 'expression')) {
    requireExactKeys(rule, ['expression']);
    if (typeof rule.expression !== 'string') throw new Error('Expression must be text');
    validateExpression(rule.expression);
    return;
  }
  const operator = rule.operator;
  if (!operator) throw new Error('Acceptance rule operator is required');
  if (operator === 'between') {
    requireExactKeys(rule, ['operator', 'min', 'max']);
    const minimum = numeric(rule.min ?? null);
    const maximum = numeric(rule.max ?? null);
    if (minimum > maximum) throw new Error('Between acceptance bounds must be ordered');
    return;
  }
  if (operator === 'contains') {
    requireExactKeys(rule, ['operator', 'value']);
    if (typeof rule.value !== 'string') throw new Error('Contains acceptance rules require a text value');
    return;
  }
  if (!['eq', 'neq', 'gt', 'gte', 'lt', 'lte'].includes(operator)) throw new Error('Unsupported acceptance operator');
  requireExactKeys(rule, ['operator', 'value']);
  if (!['eq', 'neq'].includes(operator)) numeric(rule.value ?? null);
}

export function evaluateAcceptance(rule: AcceptanceRule | undefined, value: JsonValue): string {
  if (!rule) return 'not_applicable';
  try {
    validateAcceptanceRule(rule);
    if (rule.expression !== undefined) return truthy(evaluateExpression(rule.expression, value)) ? 'conformant' : 'non_conformant';
    if (rule.operator === 'between') {
      const number = numeric(value);
      return number >= numeric(rule.min ?? null) && number <= numeric(rule.max ?? null) ? 'conformant' : 'non_conformant';
    }
    if (rule.operator === 'contains') {
      if (typeof value !== 'string' || typeof rule.value !== 'string') throw new Error('Contains requires text values');
      return value.includes(rule.value) ? 'conformant' : 'non_conformant';
    }
    const expected = rule.value ?? null;
    switch (rule.operator) {
      case 'eq': return equivalent(value, expected) ? 'conformant' : 'non_conformant';
      case 'neq': return !equivalent(value, expected) ? 'conformant' : 'non_conformant';
      case 'gt': return numeric(value) > numeric(expected) ? 'conformant' : 'non_conformant';
      case 'gte': return numeric(value) >= numeric(expected) ? 'conformant' : 'non_conformant';
      case 'lt': return numeric(value) < numeric(expected) ? 'conformant' : 'non_conformant';
      case 'lte': return numeric(value) <= numeric(expected) ? 'conformant' : 'non_conformant';
      default: return 'error';
    }
  } catch {
    return 'error';
  }
}
