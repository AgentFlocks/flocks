import { describe, expect, it } from 'vitest';
import { passwordShortfall, type PasswordRules } from './auth';

// The classes a server checks new passwords by (Unicode letter case, decimal
// digits, and as special anything that is neither a letter, a number nor
// white space): the page says the same before it sends a password.
describe('passwordShortfall', () => {
  const base: PasswordRules = { min_length: 8, require_lower: true, require_digit: true, require_upper: false, require_special: false };
  const strict: PasswordRules = { ...base, min_length: 10, require_upper: true, require_special: true };

  it.each([
    [base, 'abcdefg1', [], false],
    [base, 'abcdefgh', ['digit'], false],
    [base, 'abc1', [], true],
    [base, 'ABCDEFG1', ['lower'], false],
    [strict, 'abcdefgh12', ['upper', 'special'], false],
    [strict, 'Abcdefgh1!', [], false],
    // A space is not special, nor a letter without case; punctuation of any script is.
    [strict, 'Abcdefgh1 中', ['special'], false],
    [strict, 'Abcdefgh1，', [], false],
    // Letters of other scripts count by their case.
    [base, 'äöüäöü12', [], false],
    [base, 'ÄÖÜ12345', ['lower'], false],
    // White space is Unicode's White_Space (U+0085 is; U+FEFF, a format character, is special).
    [strict, 'Abcdefgh1\u0085', ['special'], false],
    [strict, 'Abcdefgh1\uFEFF', [], false],
  ] as const)('%o %s', (rules, password, missing, short) => {
    expect(passwordShortfall(password, rules)).toEqual({ missing: [...missing], short });
  });
});
