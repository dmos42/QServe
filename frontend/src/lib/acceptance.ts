import type { AcceptanceRule, JsonValue } from '../types';

type Token = { kind: 'number' | 'string' | 'name' | 'operator' | 'left' | 'right' | 'comma'; value: string };

function tokenize(expression: string): Token[] {
  if (expression.length > 500) throw new Error('Expression too long');
  const tokens: Token[] = [];
  let index = 0;
  while (index < expression.length) {
    const rest = expression.slice(index);
    const whitespace = rest.match(/^\s+/);
    if (whitespace) { index += whitespace[0].length; continue; }
    const number = rest.match(/^(?:\d+\.?\d*|\.\d+)/);
    if (number) { tokens.push({ kind: 'number', value: number[0] }); index += number[0].length; continue; }
    const string = rest.match(/^"(?:[^"\\]|\\.)*"/);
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

function numeric(value: JsonValue): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error('Numeric value required');
  return value;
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

function pythonRound(value: number, digits?: number): number {
  if (digits !== undefined && !Number.isInteger(digits)) throw new Error('Round digits must be an integer');
  if (digits !== undefined && Math.abs(digits) > 308) throw new Error('Round digits out of range');
  const ratio = exactRatio(value);
  const places = digits ?? 0;
  const factor = 10n ** BigInt(Math.abs(places));
  const scaled = places >= 0
    ? roundRatio(ratio.numerator * factor, ratio.denominator)
    : roundRatio(ratio.numerator, ratio.denominator * factor) * factor;
  const result = (value < 0 ? -1 : 1) * Number(scaled) / (places >= 0 ? Number(factor) : 1);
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
  const result = ((left % right) + right) % right;
  if (!Number.isFinite(result)) throw new Error('Non-finite result');
  return result;
}

class Parser {
  private index = 0;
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

  private parseOr(): JsonValue {
    let left = this.parseAnd();
    while (this.peek('or')) {
      this.take();
      const right = this.parseAnd();
      left = Boolean(left) || Boolean(right);
    }
    return left;
  }

  private parseAnd(): JsonValue {
    let left = this.parseNot();
    while (this.peek('and')) {
      this.take();
      const right = this.parseNot();
      left = Boolean(left) && Boolean(right);
    }
    return left;
  }

  private parseNot(): JsonValue {
    if (this.peek('not')) { this.take(); return !Boolean(this.parseNot()); }
    return this.parseComparison();
  }

  private parseComparison(): JsonValue {
    const left = this.parseAdditive();
    const token = this.tokens[this.index];
    if (!token || token.kind !== 'operator' || !['>', '<', '>=', '<=', '==', '!='].includes(token.value)) return left;
    this.take();
    const right = this.parseAdditive();
    switch (token.value) {
      case '>': return numeric(left) > numeric(right);
      case '<': return numeric(left) < numeric(right);
      case '>=': return numeric(left) >= numeric(right);
      case '<=': return numeric(left) <= numeric(right);
      case '==': return left === right;
      case '!=': return left !== right;
      default: throw new Error('Unsupported comparison');
    }
  }

  private parseAdditive(): JsonValue {
    let left = this.parseMultiplicative();
    while (this.peek('+') || this.peek('-')) {
      const operator = this.take().value;
      const right = this.parseMultiplicative();
      left = operator === '+' ? numeric(left) + numeric(right) : numeric(left) - numeric(right);
    }
    return left;
  }

  private parseMultiplicative(): JsonValue {
    let left = this.parseUnary();
    while (this.peek('*') || this.peek('/') || this.peek('%')) {
      const operator = this.take().value;
      const right = this.parseUnary();
      if (operator === '*') left = numeric(left) * numeric(right);
      if (operator === '/') left = divide(numeric(left), numeric(right));
      if (operator === '%') left = modulo(numeric(left), numeric(right));
    }
    return left;
  }

  private parseUnary(): JsonValue {
    if (this.peek('-')) { this.take(); return -numeric(this.parseUnary()); }
    if (this.peek('+')) { this.take(); return numeric(this.parseUnary()); }
    return this.parsePrimary();
  }

  private parsePrimary(): JsonValue {
    const token = this.take();
    if (token.kind === 'number') return Number(token.value);
    if (token.kind === 'string') return JSON.parse(token.value) as string;
    if (token.kind === 'left') {
      const value = this.parseOr();
      this.take(')');
      return value;
    }
    if (token.kind !== 'name') throw new Error('Expected value');
    if (token.value === 'value') return this.value;
    if (token.value === 'true') return true;
    if (token.value === 'false') return false;
    if (['abs', 'min', 'max', 'round'].includes(token.value)) {
      this.take('(');
      const args: JsonValue[] = [this.parseOr()];
      if (this.peek(',')) { this.take(); args.push(this.parseOr()); }
      this.take(')');
      if (args.length > 2) throw new Error('Too many arguments');
      const numbers = args.map(numeric);
      if (token.value === 'abs') {
        if (numbers.length !== 1) throw new Error('abs expects one argument');
        return Math.abs(numbers[0]);
      }
      if (token.value === 'min') return Math.min(...numbers);
      if (token.value === 'max') return Math.max(...numbers);
      if (numbers.length > 2) throw new Error('Too many arguments');
      return pythonRound(numbers[0], numbers[1]);
    }
    throw new Error('Unknown name');
  }
}

export function evaluateExpression(expression: string, value: JsonValue): JsonValue {
  return new Parser(tokenize(expression), value).parse();
}

export function validateExpression(expression: string): void {
  evaluateExpression(expression, 1);
}

export function evaluateAcceptance(rule: AcceptanceRule | undefined, value: JsonValue): string {
  if (!rule) return 'not_applicable';
  try {
    if (rule.expression) return Boolean(evaluateExpression(rule.expression, value)) ? 'conformant' : 'non_conformant';
    if (rule.operator === 'between') {
      const number = numeric(value);
      return number >= numeric(rule.min ?? null) && number <= numeric(rule.max ?? null) ? 'conformant' : 'non_conformant';
    }
    if (rule.operator === 'contains') return String(value).includes(String(rule.value)) ? 'conformant' : 'non_conformant';
    const expected = rule.value ?? null;
    const actual = typeof expected === 'number' ? numeric(value) : value;
    switch (rule.operator) {
      case 'eq': return actual === expected ? 'conformant' : 'non_conformant';
      case 'neq': return actual !== expected ? 'conformant' : 'non_conformant';
      case 'gt': return numeric(actual) > numeric(expected) ? 'conformant' : 'non_conformant';
      case 'gte': return numeric(actual) >= numeric(expected) ? 'conformant' : 'non_conformant';
      case 'lt': return numeric(actual) < numeric(expected) ? 'conformant' : 'non_conformant';
      case 'lte': return numeric(actual) <= numeric(expected) ? 'conformant' : 'non_conformant';
      default: return 'error';
    }
  } catch {
    return 'error';
  }
}
